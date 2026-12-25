# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: notes of earlier chats sorted in one call (memory_v830_sort_history). Disposable stores only."""
import copy
import re
import struct
import time
import unittest
import uuid

import test_v720_checkpoint_search as history_cases
import test_v801_catch_up as round_cases
import test_v810_remember as remember_cases
from test_v801_catch_up import FACT, OTHER_RULE, PILE, QUESTION, RULE, old_checkpoints

catch_up = round_cases.catch_up


class TheOneCall(round_cases.tidy_cases.TidyUpHelpers):
    chores = round_cases.TheCatchUpRound.chores
    history = round_cases.TheCatchUpRound.history

    def with_a_pile(self, pile=PILE):
        f = self.source_done(1); old_checkpoints(f, pile); self.chores(f)
        self.call(f, capture=True); self.prepare_here(f)
        return f, {x['text']: x['group'] for x in self.history(f)['items']}

    def sort(self, f, groups, *, operation_id=None, **more):
        request = {**self.base(f), 'operation_id': operation_id or str(uuid.uuid4()), 'source': 'history', 'groups': groups, **more}
        self.call(f)
        return f.core.execute('consolidation_disposition', {k: v for k, v in request.items() if v is not None})

    def records(self, f):
        return self.query(f, "SELECT kind,record_id,status FROM pm_records WHERE kind IN ('step','constraint') AND deleted_at_ms IS NULL ORDER BY 1,2")

    def passes(self, f):
        if not self.query(f, "SELECT 1 FROM sqlite_master WHERE name='pm65_consolidation_passes'", plane='continuity'):
            return []
        return [row['state'] for row in self.query(f, 'SELECT state FROM pm65_consolidation_passes ORDER BY created_ms', plane='continuity')]

    def test_every_kind_of_decision_in_one_call_and_the_next_notes_with_it(self):
        f, groups = self.with_a_pile(); before = len(self.records(f))
        out = self.sort(f, [{'group': groups[RULE], 'disposition': 'propose', 'propose': {'kind': 'constraint', 'summary': 'Always park the car at the harbour.'}},
                            {'group': groups[FACT], 'disposition': 'promote', 'promote': {'kind': 'step', 'summary': 'The ledger export lives in the finance folder.'}},
                            {'group': groups[QUESTION], 'disposition': 'rejected', 'reason': 'Answered long ago.'}], limit=1)
        self.assertTrue(out['ok'], out)
        data = out['data']
        self.assertEqual(out['status'], 'earlier_notes_sorted')
        self.assertEqual(data['time'], time.strftime('%H:%M', time.localtime(f.core.now() / 1000)))      # the core counts milliseconds
        self.assertEqual(sorted((r['kind'], r['status']) for r in data['records']), [('constraint', 'proposed'), ('step', 'recorded')])
        self.assertEqual(len(self.records(f)), before + 2)
        self.assertEqual(self.passes(f), ['done'])                          # opened, decided and closed by the engine
        self.assertRegex(data['time'], r'^\d\d:\d\d$')
        self.assertEqual(len(data['next_groups']), 1); self.assertNotIn(data['next_groups'][0]['text'], (RULE, FACT, QUESTION))
        self.assertEqual(data['notes_waiting'], 2); self.assertEqual(data['review']['proposals_waiting'], 1)
        # What it hands over is all the next call needs, and the list says the same.
        f.request_ref = data['active_request_ref']
        left = [x['text'] for x in self.history(f)['items']]
        self.assertEqual(len(left), 2); self.assertFalse({RULE, FACT, QUESTION} & set(left))
        note = self.query(f, 'SELECT payload_json FROM checkpoints ORDER BY created_ts DESC LIMIT 1', plane='continuity')[0]['payload_json']
        for text in (RULE, FACT, QUESTION):
            self.assertIn(text, note)                                       # word for word in this chat's own checkpoint

    def test_the_same_call_again_makes_nothing_twice_and_finishes_what_was_interrupted(self):
        f, groups = self.with_a_pile(); before = len(self.records(f))
        call = [{'group': groups[FACT], 'disposition': 'promote', 'promote': {'kind': 'step', 'summary': 'The ledger export lives in the finance folder.'}},
                {'group': groups[QUESTION], 'disposition': 'rejected'}]
        operation = str(uuid.uuid4()); reference = copy.deepcopy(self.base(f)['active_request_ref'])

        def stop(point, *rest, **more):
            if point == 'pm65_dispositions_committed':
                raise RuntimeError('the power went out')
        f.core.fault_hook = stop
        cut = self.sort(f, call, operation_id=operation)
        f.core.fault_hook = None
        self.assertFalse(cut['ok'], cut); self.assertIn('identical call again', cut['error']['message'])
        self.assertEqual(self.passes(f), ['open'])
        for _ in range(2):
            out = self.sort(f, call, operation_id=operation, active_request_ref=reference)
            self.assertTrue(out['ok'], out)
            self.assertEqual([r['kind'] for r in out['data']['records']], ['step'])
            self.assertEqual(len(self.records(f)), before + 1)
            self.assertEqual(self.passes(f), ['done'])

    def test_groups_that_say_the_same_go_into_one_record(self):
        f, groups = self.with_a_pile(); before = len(self.records(f))
        out = self.sort(f, [{'group': groups[RULE], 'disposition': 'propose', 'propose': {'kind': 'constraint', 'summary': 'Park at the harbour; send no invoice without its number.'},
                             'origins': [groups[OTHER_RULE]]}])
        self.assertTrue(out['ok'], out); self.assertEqual(len(self.records(f)), before + 1)
        self.assertFalse({RULE, OTHER_RULE} & {x['text'] for x in out['data']['next_groups']})

    def test_a_full_review_leaves_a_proposal_in_the_list(self):
        f, groups = self.with_a_pile(); self.setting(f, 'review_proposals_max: 1')
        rule = lambda text: {'group': groups[text], 'disposition': 'propose', 'propose': {'kind': 'constraint', 'summary': text + '.'}}  # noqa: E731
        out = self.sort(f, [rule(RULE), rule(OTHER_RULE), {'group': groups[QUESTION], 'disposition': 'rejected'}])
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['left_for_later']['groups'], [groups[OTHER_RULE]])
        self.assertEqual(out['data']['review'], {'proposals_waiting': 1, 'proposals_max': 1, 'room': 0})
        self.assertEqual({x['field'] for x in out['data']['next_groups']}, {'evidence'})             # and offers none meanwhile
        f.request_ref = out['data']['active_request_ref']                    # it waits still; what was dealt with is passed over
        more = self.sort(f, [{'group': groups[x], 'disposition': 'rejected'} for x in (RULE, OTHER_RULE, QUESTION)]); self.assertTrue(more['ok'], more)
        self.assertEqual(set(more['data']['passed_over']['groups']), {groups[RULE], groups[QUESTION]})

    def test_what_is_not_a_list_of_groups_is_refused_and_nothing_is_saved(self):
        f, groups = self.with_a_pile(); before, passes = self.records(f), self.passes(f)
        some = groups[FACT]
        for wrong, words in (([], '1 to 20'), ([{'group': some}], '1 to 20'), ([{'group': some, 'disposition': 'rejected'}] * 2, 'named once'),
                             ([{'group': '0' * 64, 'disposition': 'rejected'}], 'No such group'), ([{'group': some, 'disposition': 'promote'}], '"promote" is'),
                             ([{'group': some, 'disposition': 'rejected', 'promote': {'kind': 'step', 'summary': 'x'}}], 'belong to a group'),
                             ([{'group': some, 'disposition': 'promoted'}], '1 to 20')):
            with self.subTest(words=words):
                out = self.sort(f, wrong); self.assertFalse(out['ok'], out)
                self.assertEqual(out['error']['code'], 'VALIDATION_ERROR'); self.assertIn(words, out['error']['message'])
        out = self.sort(f, None, items=[]); self.assertFalse(out['ok'])
        out = self.sort(f, [{'group': some, 'disposition': 'rejected'}], source='task'); self.assertIn('belong to "source": "history"', out['error']['message'])
        self.assertEqual((self.records(f), self.passes(f)), (before, passes))


class AFreshChat(remember_cases.RememberHelpers):
    """A chat with no lease and no pass of its own, as the evening's is."""
    chores = round_cases.TheCatchUpRound.chores

    def ask(self, f, operation, **more):
        self.call(f)
        request = {k: v for k, v in self.note(f, None).items() if k not in ('payload', 'remember', 'operation_id')}
        request = {**request, 'active_request_ref': getattr(f, 'reference', None) or f.h.current(f)['ref'], **more}
        return f.core.execute(operation, {k: v for k, v in request.items() if v is not None or k == 'expected_owner_task_run_id'})

    def test_it_needs_only_the_rules_first_and_the_engine_claims_for_it(self):
        f = self.chat(model=True); old_checkpoints(f, PILE); self.chores(f)
        listed = self.ask(f, 'consolidation_queue', source='history', limit=20); self.assertTrue(listed['ok'], listed)
        self.assertRegex(listed['data']['time'], r'^\d\d:\d\d$')
        groups = {x['text']: x['group'] for x in listed['data']['items']}
        sort = lambda *items: self.ask(f, 'consolidation_disposition', source='history', groups=list(items), operation_id=str(uuid.uuid4()))  # noqa: E731
        fact = {'group': groups[FACT], 'disposition': 'promote', 'promote': {'kind': 'step', 'summary': FACT + '.'}}
        refused = sort(fact); self.assertEqual(refused['error']['code'], 'TASK_LEASE_REQUIRED')
        task, fence = re.search(r'"task_id": "([^"]+)", "expected_fence": (\d+), "expected_owner_task_run_id": null', refused['error']['message']).groups()
        claim = self.ask(f, 'task_lease', operation_id=str(uuid.uuid4()), action='claim', task_id=task, expected_fence=int(fence),
                         expected_owner_task_run_id=None, active_request_ref=None)
        self.assertTrue(claim['ok'], claim); f.fence = claim['data']['fence']       # exactly the call the refusal names
        refused = sort(fact); self.assertEqual(refused['error']['code'], 'CONTEXT_REQUIRED'); self.assertIn('rules that always apply', refused['error']['message'])
        self.own_prepare(f)
        out = sort(fact); self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['task_fence'], f.fence)
        f.reference = out['data']['active_request_ref']
        more = sort({'group': groups[QUESTION], 'disposition': 'rejected'}); self.assertTrue(more['ok'], more)      # the same lease again
        self.assertEqual(more['data']['task_fence'], out['data']['task_fence'])

    def test_beside_a_note_stands_what_the_project_has_already(self):
        f = self.chat(model=True); old_checkpoints(f, PILE)
        saved = self.remember(f, [{'kind': 'step', 'summary': 'The ledger export lives in the finance folder, since March.'}]); self.assertTrue(saved['ok'], saved)
        self.chores(f)
        # The record's own search vector, as the project's model (a stand-in here) makes it in the background.
        ref, model = saved['data']['remembered']['records'][0], f.core.embedding_config.get('model')
        vector = history_cases.stand_in(['The ledger export lives in the finance folder, since March.'], None, 5)[0]
        with history_cases.authorized(f.memory / 'memory.sqlite') as conn:
            conn.create_function('pm_write_authorized', 0, lambda: 1); conn.create_function('pm_writer_api_version', 0, lambda: 2)
            fields = {'kind': ref['kind'], 'record_id': ref['id'], 'record_version': ref['version'], 'provider_fingerprint': 'f' * 64, 'model_id': model,
                      'dimension': len(vector), 'encoding': 'f32le', 'vector': struct.pack('<%df' % len(vector), *vector)}
            for row in conn.execute('PRAGMA table_info(pm_vectors)').fetchall():
                if row[3] and row[4] is None and row[1] not in fields:
                    fields[row[1]] = 1 if 'INT' in row[2].upper() else 'x' * 64
            conn.execute('INSERT INTO pm_vectors(%s) VALUES (%s)' % (','.join(fields), ','.join('?' for _ in fields)), list(fields.values())); conn.commit()
        listed = self.ask(f, 'consolidation_queue', source='history', limit=20, active_request_ref=saved['data']['active_request_ref'])['data']['items']
        found = {x['text']: x.get('saved_already') for x in listed}
        self.assertEqual([r['summary'] for r in found[FACT]], ['The ledger export lives in the finance folder, since March.'])
        self.assertGreater(found[FACT][0]['alike'], 0.6); self.assertIsNone(found[RULE])


if __name__ == '__main__':
    unittest.main()
