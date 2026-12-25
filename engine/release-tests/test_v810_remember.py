# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1.0: a checkpoint call may also say what lasts ("remember", memory_v810_remember).

One call saves the checkpoint and makes lasting records of the facts it names: a step, a task or an artifact as a
record, a decision or a rule as proposed for the person. The engine makes the guarded save's own calls. A fact that is
the result the request declared is saved as that result; a fact whose save is refused stays in the checkpoint word for
word; nothing is made twice. For a chat with its own turn identity and for one under a standing grant, and through the
plugin servers' own front door. Disposable stores and synthetic host contexts only; not desktop proof.
"""
import copy
import json
import unittest
import uuid

import test_v801_tidy_up as tidy_cases
import test_v803_tidy_up_front_door as door_cases
import test_v620_m2_full_recovery as recovery_cases
import test_v720_checkpoint_search as search_cases

FACT = 'The weekly batch is built on Mondays.'
RULE = 'Never send a batch before the person has read it.'


class RememberHelpers(tidy_cases.TidyUpHelpers):
    def chat(self, *, lease=False, model=False):
        """A chat with a captured request and nothing else: no lease, no pass, no preparation of its own. `model`: the
        project's search model answers (a stand-in)."""
        h = self.HELPER(); self.addCleanup(h.doCleanups); f = h.fresh_captured('local-direct'); f.h = h; f.fence = None
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  v65_consolidation_enabled: true\n')
        if model:
            config = f.memory / 'config.yaml'
            config.write_text(config.read_text(encoding='utf-8').replace('mode: off', 'mode: auto', 1), encoding='utf-8')
            f.core.provider = search_cases.stand_in
            # every real call reads the settings anew; this long-lived core is told what they are now
            f.core.policy_hash = f.module.Core(f.core.L, str(f.db)).policy_hash
        self.call(f, capture=True)
        if lease:
            ready = f.core.execute('prepare_context', h.prepare_request(f, input_mode='current_request')); self.assertTrue(ready['ok'], ready)
            claim = f.core.execute('task_claim', h.request(f, context_id=ready['data']['context_id'], task_id='TASK-A', expected_fence=0,
                                                          lease_seconds=600)); self.assertTrue(claim['ok'], claim)
            f.fence = claim['data']['fence']
        return f

    def note(self, f, facts, **changes):
        """The short form a chat sends: the note alone, and what to remember."""
        request = {k: v for k, v in f.h.request(f).items() if k in ('api_version', 'request_id', 'project_id', 'store_epoch', 'host_session_key',
                                                                   'agent_id', 'task_run_id', 'context_generation')}
        request.update(operation_id=str(uuid.uuid4()), remember=facts,
                       payload={'payload_version': 3, 'objective': 'Prepare the batch', 'current_subtask': 'Check the sheet',
                                'exact_next_action': 'Send it to the person', 'last_completed': 'Counted the rows'})
        if f.fence is not None:
            request['task_fence'] = f.fence
        request.update(changes)
        return {k: v for k, v in request.items() if v is not None}

    def remember(self, f, facts, **changes):
        self.call(f)
        return f.core.execute('checkpoint_task', self.note(f, facts, **changes))

    def selected(self, f):
        return self.query(f, "SELECT active_request_id FROM pm_request_bindings WHERE selected=1 AND binding_state='active'")[0]['active_request_id']

    def payload(self, f, checkpoint_id):
        return json.loads(self.query(f, 'SELECT payload_json FROM checkpoints WHERE checkpoint_id=?', (checkpoint_id,), plane='continuity')[0]['payload_json'])


    def own_prepare(self, f):
        self.call(f)
        out = f.core.execute('prepare_context', f.h.prepare_request(f, input_mode='current_request', **({'task_fence': f.fence} if f.fence is not None else {})))
        self.assertTrue(out['ok'], out)
        return out['data']['context_id']

    def baseline(self, f):
        return self.query(f, 'SELECT baseline_required FROM pm_task_runs WHERE task_run_id=?', (f.identity['task_run_id'],))[0]['baseline_required']

    def complete_next(self, f, saved, consolidation, context=None):
        self.call(f)
        request = {k: v for k, v in self.note(f, None).items() if k not in ('payload', 'remember')}
        return f.core.execute('request_complete', {**request, 'operation_id': str(uuid.uuid4()), 'consolidation': consolidation,
                                                  'context_id': context or saved['data']['remembered']['context_id'],
                                                  'active_request_ref': saved['data']['active_request_ref'], 'budget': {'max_bytes': 131072}})


class RememberTests(RememberHelpers):
    def test_one_call_saves_the_checkpoint_and_the_facts(self):
        f = self.chat(); before = f.h.current(f)['ref']
        kinds = ("SELECT operation_type FROM pm_commits WHERE operation_type IN ('request_plan_action','commit_memory',"
                 "'promote_task_checkpoint','task_lease') ORDER BY rowid")
        earlier = len(self.query(f, kinds))
        out = self.remember(f, [{'kind': 'step', 'summary': FACT, 'details': 'Said while the sheet was checked.'},
                                {'kind': 'task', 'summary': 'Ask the supplier for the new price list', 'next_action': 'Write the mail'},
                                {'kind': 'constraint', 'summary': RULE}])
        self.assertTrue(out['ok'], out); data = out['data']
        told = data['remembered']
        self.assertEqual([(r['kind'], r['status']) for r in told['records']], [('step', 'recorded'), ('task', 'pending'), ('constraint', 'proposed')])
        self.assertIn('applies only after they accept', told['proposed_note'])
        self.assertNotIn('kept_as_notes', told)
        # the records are the chat's own words, and nobody accepted anything
        rows = {r['kind']: r for r in self.records(f)}
        self.assertEqual(set(rows), {'step', 'task', 'constraint'})
        self.assertEqual((rows['constraint']['status'], rows['constraint']['required_candidate']), ('proposed', 0))
        self.assertEqual(self.content(f, rows['step']['record_id'])['content'], {'summary': FACT, 'details': 'Said while the sheet was checked.'})
        # the checkpoint is the chat's own, bound to the request as it is now, and names the records in its notes
        saved = self.payload(f, data['checkpoint_id'])
        self.assertEqual(saved['last_completed'], 'Counted the rows')
        self.assertEqual(saved['notes'], ['Lasting record ' + r['kind'] + ' ' + r['id'] + ' (' + r['status'] + ')' for r in told['records']])
        self.assertEqual(saved['evidence'], [])
        now = f.h.current(f)['ref']
        self.assertEqual((data['active_request_ref'], saved['active_request_ref']), (now, now))
        self.assertEqual(now['record_version'], before['record_version'] + 1)
        # one guarded save, by the usual calls, each with its receipt; no pass, no lease
        self.assertEqual([r['operation_type'] for r in self.query(f, kinds)][earlier:], ['request_plan_action', 'commit_memory'])
        # and the lasting facts are found by the next search
        tree = self.query(f, "SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        found = f.core.execute('search_memory', {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2, 'worktree_id': 'WT-main',
                                                'expected_worktree_sha256': f.core._worktree_fingerprint(tree), 'query': 'when is the weekly batch built', 'max_records': 5})
        self.assertIn(rows['step']['record_id'], [x['id'] for x in found['data']['relevant']])

    def test_the_result_the_request_declared_is_saved_as_that_result_and_the_request_can_be_completed_next(self):
        # "Please remember this for later chats: ...", in a chat that has nothing captured for it yet
        f = self.chat(model=True); said = 'The archive key hangs behind the blue door.'
        body = self.content(f, f.h.current(f)['ref']['id'])['content']['request']; output = 'kept-fact'
        new = {**{k: copy.deepcopy(body[k]) for k in ('request_format', 'date_scope', 'scope')}, 'active_request_id': 'REQ-' + str(uuid.uuid4()),
               'workflow_id': 'remember-this', 'objective': 'Remember where the archive key hangs', 'required_outputs': [output],
               'completion_conditions': [{'condition_id': 'fact-kept', 'validator': 'manifest_fields_equal', 'output_id': output, 'expected': {'summary': said}}]}
        f.h.observe(f); self.call(f)
        captured = f.core.execute('request_capture', f.h.capture_request(f, mode='additional', body=new, select_new=True)); self.assertTrue(captured['ok'], captured)
        self.assertEqual(self.selected(f), new['active_request_id']); f.active_request_id = new['active_request_id']
        fact = {'kind': 'step', 'summary': said}
        out = self.remember(f, [fact, {'kind': 'step', 'summary': FACT}])
        self.assertTrue(out['ok'], out)
        self.assertEqual(len(out['data']['remembered']['records']), 2)
        links = [json.loads(r['output_refs_json']) for r in self.query(f, 'SELECT output_refs_json FROM pm_request_actions ORDER BY rowid')]
        self.assertEqual(links[-2:], [[output], [tidy_cases.TIDY_OUTPUT]])
        # and the request can be completed next: no plan and no save of its own. This chat never prepared, so it still has to (that is
        # how it gets the rules that always apply): what the engine prepared for its own save is not the chat's.
        told = out['data']['remembered']; self.assertIn('memory_prepare_context once', told['next']); self.assertNotIn('context_id', told)
        self.assertEqual(self.baseline(f), 1)
        self.assertEqual([r['revoked_at_ms'] is None for r in self.query(f, 'SELECT revoked_at_ms FROM pm_contexts')], [False])
        context = self.own_prepare(f)
        for row in self.query(f, "SELECT receipt_id FROM pm_commits WHERE operation_type='commit_memory'"):
            self.drain(f, row['receipt_id'])              # the installed engine does this itself when a request is completed
        # 8.3.0: the call said itself what lasts, so nothing of it is left to sort and the request is done with one more call
        self.assertIn('"consolidation": "done"', told['next'])
        self.assertEqual(self.payload(f, out['data']['checkpoint_id'])['notes'][0].split(' (')[1], 'recorded), what this request asked for')
        done = self.complete_next(f, out, 'done', context); self.assertTrue(done['ok'], done)
        self.drain(f, done['receipt_id']); self.call(f)
        request = {k: v for k, v in self.note(f, None).items() if k not in ('operation_id', 'payload', 'remember')}
        read = f.core.execute('resume_task', {**request, 'budget': {'max_bytes': 65536}}); self.assertTrue(read['ok'], read)
        self.assertEqual(read['data']['completion_state'], 'completed')

    def test_only_the_lines_the_call_settled_itself_need_no_sorting(self):
        # 8.3.0: a remembered fact in the same words is not sorted a second time; what says more still waits.
        f = self.chat(); rule = 'Always send the invoice as a PDF.'
        payload = {'payload_version': 3, 'objective': 'Prepare the batch', 'current_subtask': 'Check the sheet', 'exact_next_action': 'Send it',
                   'last_completed': 'Counted the rows', 'evidence': ['The sheet has 40 rows', 'always  send the invoice as a PDF'],
                   'user_constraints': [rule]}
        out = self.remember(f, [{'kind': 'constraint', 'summary': rule}], payload=payload); self.assertTrue(out['ok'], out)
        saved = self.payload(f, out['data']['checkpoint_id'])
        self.assertEqual(saved['notes'][0].split('(proposed)')[1], ', in the same words as evidence 2, in the same words as user_constraints 1')
        self.assertEqual(saved['user_constraints'], [rule])                       # the checkpoint itself keeps every line
        remember = f.module.load_module('pm830_remember_settled', 'memory_v810_remember.py')
        state = {(field, value): remember.settled(saved, field, value) for field in ('last_completed', 'evidence', 'user_constraints')
                 for value in ([saved[field]] if type(saved[field]) is str else saved[field])}
        self.assertEqual(state, {('last_completed', 'Counted the rows'): False,          # the request asked for more than this fact
                                 ('evidence', 'The sheet has 40 rows'): False, ('evidence', 'always  send the invoice as a PDF'): True,
                                 ('user_constraints', rule): True})
        self.assertIn('the 2 notes of this checkpoint that say more', out['data']['remembered']['next'])
        waiting = self.query(f, 'SELECT payload_json FROM checkpoints', plane='continuity'); self.assertEqual(len(waiting), 1)
        # A line that only looks like one of the engine's settles nothing.
        forged = dict(saved, notes=['Lasting record step X (recorded), in the same words as evidence 9', 'Lasting record: all of it'])
        self.assertFalse(any(remember.settled(forged, 'evidence', value) for value in forged['evidence']))

    def test_a_refused_save_keeps_the_facts_in_the_checkpoint_word_for_word(self):
        f = self.chat()
        note = self.note(f, [{'kind': 'step', 'summary': FACT, 'details': 'Said by the person.'}, {'kind': 'decision', 'summary': RULE}])
        # nothing that shows this chat's current turn: the preparation refuses, as it would for the chat itself
        f.core.recovery_input_attestor = None
        for name in ('current_request_observer', 'standing_grant', 'standing_grant_mode', 'native_request_identity'):
            f.core.__dict__.pop(name, None)
        out = f.core.execute('checkpoint_task', note)
        self.assertTrue(out['ok'], out); told = out['data']['remembered']
        self.assertEqual((told['records'], told['kept_as_notes'], told['refusal']['code']), ([], 2, 'CURRENT_REQUEST_CAPTURE_REQUIRED'))
        self.assertIn('not lasting records yet', told['message'])
        self.assertEqual(self.payload(f, out['data']['checkpoint_id'])['evidence'], [FACT + '\nSaid by the person.', RULE])
        self.assertEqual(self.records(f), [])

    def test_a_chat_that_prepared_completes_with_what_the_reply_hands_over(self):
        f = self.chat(); self.own_prepare(f); self.assertEqual(self.baseline(f), 0)
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}]); self.assertTrue(out['ok'], out)
        told = out['data']['remembered']; self.assertIn('memory_request_complete with this context_id', told['next'])
        self.assertEqual(self.baseline(f), 0)
        self.assertEqual(self.query(f, 'SELECT revoked_at_ms FROM pm_contexts WHERE context_id=?', (told['context_id'],)), [{'revoked_at_ms': None}])

    def test_after_a_compaction_the_chat_prepares_first(self):
        f = self.chat(); self.own_prepare(f); self.call(f)
        base = {k: v for k, v in self.note(f, None).items() if k not in ('payload', 'remember', 'request_id', 'operation_id')}
        reset = f.core.execute('context_reset', {**base, 'request_id': str(uuid.uuid4()), 'operation_id': str(uuid.uuid4()), 'reason': 'compaction',
                                                'previous_context_generation': f.identity['context_generation']}); self.assertTrue(reset['ok'], reset)
        f.identity['context_generation'] = reset['data']['context_generation']
        self.assertEqual((self.baseline(f), f.identity['context_generation']), (1, 1))
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}]); self.assertTrue(out['ok'], out)
        told = out['data']['remembered']
        self.assertEqual((told['records'], told['kept_as_notes'], told['refusal']['code']), ([], 1, 'CONTEXT_REQUIRED'))
        self.assertIn('memory_prepare_context once', told['message'])
        self.assertEqual(self.payload(f, out['data']['checkpoint_id'])['evidence'], [FACT]); self.assertEqual((self.baseline(f), self.records(f)), (1, []))
        self.own_prepare(f)
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}]); self.assertTrue(out['ok'], out)
        self.assertEqual(len(out['data']['remembered']['records']), 1)

    def test_a_task_that_is_done_is_saved_anew_when_it_is_owed_again(self):
        f = self.chat(); task = {'kind': 'task', 'summary': 'Send the monthly statement'}
        first = self.remember(f, [task]); self.assertTrue(first['ok'], first); made = first['data']['remembered']['records'][0]
        review = f.module.load_module('pm810_test_review', 'memory_v70_person_review.py')
        row = self.query(f, 'SELECT payload_sha256 FROM pm_versions WHERE record_id=? AND version=1', (made['id'],))[0]
        done = review.review(review.prepare_core(f.module, f.core.L, f.db, seconds=20), f.module, kind='task', record_id=made['id'], expected_version=1,
                             expected_sha256=row['payload_sha256'], action='done', operation_id=str(uuid.uuid4()), project_id=f.identity['project_id'],
                             store_epoch=f.identity['store_epoch'], session='panel-session', actor='the person')
        self.assertEqual(done['record']['status'], 'done')
        self.call(f, capture=True)
        out = self.remember(f, [task]); self.assertTrue(out['ok'], out); again = out['data']['remembered']['records'][0]
        self.assertNotEqual(again['id'], made['id']); self.assertNotIn('already', again); self.assertEqual(again['status'], 'pending')

    def test_a_live_lease_is_respected(self):
        f = self.chat(lease=True); fence, f.fence = f.fence, None
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}])
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['remembered']['refusal']['code'], 'FENCE_EXPIRED', 'the lease was not named: no save, as for any other call')
        self.assertEqual(self.records(f), [])
        f.fence = fence
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}])
        self.assertTrue(out['ok'], out); self.assertEqual(len(out['data']['remembered']['records']), 1)

    def test_the_same_call_again_makes_nothing_twice(self):
        f = self.chat(); note = self.note(f, [{'kind': 'step', 'summary': FACT}])
        self.call(f); first = f.core.execute('checkpoint_task', copy.deepcopy(note)); self.assertTrue(first['ok'], first)
        self.call(f); again = f.core.execute('checkpoint_task', copy.deepcopy(note)); self.assertTrue(again['ok'], again)
        self.assertTrue(again['replayed'])
        self.assertEqual((again['data']['checkpoint_id'], again['data']['remembered']), (first['data']['checkpoint_id'], first['data']['remembered']))
        self.assertEqual(len(self.records(f)), 1)

    def test_interrupted_between_the_facts_and_the_checkpoint(self):
        f = self.chat(); note = self.note(f, [{'kind': 'step', 'summary': FACT}, {'kind': 'constraint', 'summary': RULE}])
        kept = f.core.fault_hook

        def stop(point, *rest):
            if point == 'm2_checkpoint_authority_validated':
                raise RuntimeError('stopped here by the test')
            return kept(point, *rest) if kept else None
        f.core.fault_hook = stop
        self.call(f); out = f.core.execute('checkpoint_task', copy.deepcopy(note)); f.core.fault_hook = kept
        self.assertFalse(out['ok'], out)
        self.assertIn('Send the identical call again', out['data']['remembered_note'])
        self.assertEqual(len(self.records(f)), 2, 'the facts are saved')
        self.call(f); out = f.core.execute('checkpoint_task', copy.deepcopy(note)); self.assertTrue(out['ok'], out)
        self.assertEqual({r['kind'] for r in out['data']['remembered']['records']}, {'step', 'constraint'})
        self.assertNotIn('kept_as_notes', out['data']['remembered'])
        self.assertEqual(len(self.records(f)), 2, 'and not made twice')

    def test_a_fact_known_in_the_same_words_is_not_saved_again(self):
        f = self.chat()
        first = self.remember(f, [{'kind': 'step', 'summary': FACT}]); self.assertTrue(first['ok'], first)
        self.call(f, capture=True)
        out = self.remember(f, [{'kind': 'step', 'summary': FACT + ' '}, {'kind': 'step', 'summary': 'The price list changes in March.'}])
        self.assertTrue(out['ok'], out)
        records = out['data']['remembered']['records']
        self.assertEqual([r.get('already', False) for r in records], [True, False])
        self.assertEqual(records[0]['id'], first['data']['remembered']['records'][0]['id'])
        self.assertEqual(len(self.records(f)), 2)

    def test_what_the_person_deleted_is_not_saved_again(self):
        f = self.chat()
        first = self.remember(f, [{'kind': 'step', 'summary': FACT}]); self.assertTrue(first['ok'], first)
        made = first['data']['remembered']['records'][0]
        review = f.module.load_module('pm810_test_review', 'memory_v70_person_review.py')
        row = self.query(f, 'SELECT payload_sha256 FROM pm_versions WHERE record_id=? AND version=1', (made['id'],))[0]
        core = review.prepare_core(f.module, f.core.L, f.db, seconds=20)
        gone = review.review(core, f.module, kind='step', record_id=made['id'], expected_version=1, expected_sha256=row['payload_sha256'], action='delete',
                             operation_id=str(uuid.uuid4()), project_id=f.identity['project_id'], store_epoch=f.identity['store_epoch'], session='panel-session', actor='the person')
        self.assertEqual(gone['record']['status'], 'deleted')
        self.call(f, capture=True)
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}, {'kind': 'step', 'summary': 'The price list changes in March.'}])
        self.assertTrue(out['ok'], out); told = out['data']['remembered']
        self.assertEqual(told['deleted_by_the_person'], [{'kind': 'step', 'id': made['id']}]); self.assertIn('Recently deleted', told['deleted_note'])
        self.assertEqual(len(told['records']), 1); self.assertNotIn('kept_as_notes', told)
        self.assertNotIn(FACT, json.dumps(self.payload(f, out['data']['checkpoint_id'])['evidence']))
        self.assertEqual([r['status'] for r in self.records(f)], ['deleted', 'recorded'] if made['id'] < told['records'][0]['id'] else ['recorded', 'deleted'])

    def test_with_reviews_full_a_proposal_waits_as_a_note(self):
        f = self.chat()
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('  review_proposals_max: 1\n')
        out = self.remember(f, [{'kind': 'constraint', 'summary': RULE}, {'kind': 'decision', 'summary': 'Use the blue sheet'}, {'kind': 'step', 'summary': FACT}])
        self.assertTrue(out['ok'], out); told = out['data']['remembered']
        self.assertEqual(sorted(r['kind'] for r in told['records']), ['constraint', 'step'])
        self.assertEqual(told['kept_as_notes'], 1); self.assertIn('1 proposal(s) wait: 1 proposed', told['message'])
        self.assertEqual(self.payload(f, out['data']['checkpoint_id'])['evidence'], ['Use the blue sheet'])

    def test_what_is_not_a_list_of_facts_is_refused_before_anything_is_saved(self):
        f = self.chat(); before = len(self.query(f, 'SELECT 1 FROM checkpoints', plane='continuity'))
        for facts in ([], 'x', [{'kind': 'step'}], [{'kind': 'request', 'summary': 'x'}], [{'kind': 'step', 'summary': 'x', 'status': 'accepted'}],
                      [{'kind': 'constraint', 'summary': 'x', 'status': 'accepted'}], [{'kind': 'artifact', 'summary': 'x'}],
                      [{'kind': 'artifact', 'summary': 'x', 'path': '/etc/passwd'}], [{'kind': 'step', 'summary': FACT}] * 2,
                      [{'kind': 'step', 'summary': 'fact %d' % n} for n in range(11)], [{'kind': 'step', 'summary': 'x', 'id': 'REQ-1'}],
                      [{'kind': 'step', 'summary': 'fact %d' % n, 'details': 'x' * 3900} for n in range(10)]):
            with self.subTest(facts=str(facts)[:60]):
                out = self.remember(f, facts)
                self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'VALIDATION_ERROR')
                self.assertIn('Nothing was saved', out['error']['message'])
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}, {'kind': 'note', 'summary': 'x'}])
        self.assertIn('Fact 2 of "remember"', out['error']['message']); self.assertIn('The kinds are step, task, artifact, decision and constraint', out['error']['message'])
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}], payload={'payload_version': 3, 'objective': 'x'})
        self.assertFalse(out['ok'], out)
        self.assertEqual(self.records(f), [], 'a checkpoint that is refused saves no fact either')
        self.assertEqual(len(self.query(f, 'SELECT 1 FROM checkpoints', plane='continuity')), before)

    def test_what_it_saved_counts_as_learned(self):
        import contextlib, sqlite3, time
        import memory_v801_tidy_up as tidy
        f = self.chat()
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}, {'kind': 'constraint', 'summary': RULE}]); self.assertTrue(out['ok'], out)

        def opened(name):
            conn = sqlite3.connect('file:%s?mode=ro' % (f.memory / name), uri=True); conn.row_factory = sqlite3.Row
            return contextlib.closing(conn)
        with opened('memory.sqlite') as durable, opened('runtime/continuity.sqlite') as continuity:
            week = tidy.activity(durable, continuity, f.core.now())
        self.assertEqual(week['learned'], {'promoted': 1, 'proposed': 1, 'records': 2, 'remembered': 2})
        self.assertFalse(tidy.nothing_learned({**week, 'passes_in_days': 3, 'notes_decided_in_days': 90}))
        self.assertIsNotNone(time)

    def test_the_queue_can_list_only_the_notes_that_wait(self):
        f = self.in_pass(5)
        out = self.dispose(f, [self.choice(n, 'kept_provisional') for n in f.items[:3]]); self.assertTrue(out['ok'], out)

        def queue(**more):
            request = self.base(f, **more); request.pop('operation_id'); request.pop('task_fence'); self.call(f)
            return f.core.execute('consolidation_queue', request)
        every, waiting = queue(), queue(waiting_only=True)
        self.assertTrue(waiting['ok'], waiting)
        self.assertEqual(len(every['data']['items']), 5)
        self.assertEqual({n['origin_key'] for n in waiting['data']['items']}, {n['origin_key'] for n in f.items[3:]})
        self.assertEqual((waiting['data']['sorted_passed_over'], waiting['data']['has_more'], waiting['data']['next_cursor']), (3, False, None))
        one = queue(waiting_only=True, limit=1); self.assertEqual(len(one['data']['items']), 1); self.assertTrue(one['data']['has_more'])
        two = queue(waiting_only=True, limit=1, cursor=one['data']['next_cursor']); self.assertEqual(len(two['data']['items']), 1)
        self.assertNotEqual(one['data']['items'][0]['origin_key'], two['data']['items'][0]['origin_key'])
        for wrong in ({'waiting_only': 'yes'}, {'waiting_only': True, 'source': 'history'}):
            refused = queue(**wrong); self.assertFalse(refused['ok']); self.assertEqual(refused['error']['code'], 'VALIDATION_ERROR')

    def test_nobody_else_can_use_the_reserved_output(self):
        f = self.chat()
        body = self.content(f, f.h.current(f)['ref']['id'])['content']['request']
        action = {'action_id': 'ACT-' + str(uuid.uuid4()), 'action_type': 'source_operation', 'output_refs': [tidy_cases.TIDY_OUTPUT], 'condition_refs': [],
                  'original_operation_id': str(uuid.uuid4()), 'external_key': None, 'may_external_effect': False,
                  'expected': {**{k: body[k] for k in ('workflow_id', 'date_scope', 'scope')}, 'outputs': {tidy_cases.TIDY_OUTPUT: {}}}}
        self.call(f)
        request = f.h.request(f, action=action, action_sha256=f.core._digest(action) if hasattr(f.core, '_digest') else None)
        request = {k: v for k, v in request.items() if v is not None}
        out = f.core.execute('request_plan_action', request)
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'COMPLETION_EVIDENCE_INCOMPLETE')
        self.assertIn('belongs to tidy-up passes', out['error']['message'])

    def test_a_long_form_checkpoint_and_waiting_messages_work_with_it(self):
        f = self.chat()
        long = recovery_cases.FullRecoveryTests.checkpoint_request(f.h, f)
        long['remember'] = [{'kind': 'step', 'summary': FACT}]
        self.call(f); out = f.core.execute('checkpoint_task', long); self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['active_request_ref'], f.h.current(f)['ref'])
        self.assertEqual(self.payload(f, out['data']['checkpoint_id'])['active_request_ref'], f.h.current(f)['ref'])


class RememberUnderAStandingGrant(RememberTests):
    HELPER = tidy_cases.TidyUpUnderAStandingGrant.HELPER
    GRANT = True


class RememberThroughTheServer(door_cases.ThroughTheServer, RememberHelpers):
    """Every call through the plugin server's own front door, which decides what that one call is given."""
    test_the_server_gives_a_disposition_call_what_its_own_save_needs = None
    test_notes_the_earlier_server_refused_are_saved_by_the_next_pass = None

    def test_a_call_that_names_the_request_may_file_waiting_messages_in_the_same_go(self):
        # 8.3.0: until now such a call filed the messages and was then refused as STALE_REQUEST: its own filing had moved the reference on.
        for facts in (None, [{'kind': 'step', 'summary': FACT}]):
            with self.subTest(facts=facts):
                f = self.chat(); reference = f.h.current(f)['ref']
                f.h.observe(f); self.call(f)
                request = self.note(f, facts, active_request_ref=copy.deepcopy(reference),
                                    waiting_input={'mode': 'no_request_change', 'reason': 'A thank you, nothing else'})
                out = f.core.execute('checkpoint_task', request); self.assertTrue(out['ok'], out)
                self.assertEqual(out['data']['waiting_input_filed'], 1)
                self.assertGreater(out['data']['active_request_ref']['input_revision'], reference['input_revision'])
                # a reference that was old before the call is refused as before, and nothing is filed
                f.h.observe(f); self.call(f)
                old = f.core.execute('checkpoint_task', self.note(f, None, active_request_ref=copy.deepcopy(reference),
                                                                 waiting_input={'mode': 'no_request_change', 'reason': 'Again'}))
                self.assertFalse(old['ok']); self.assertEqual(old['error']['code'], 'STALE_REQUEST')

    def test_the_server_gives_a_checkpoint_that_remembers_what_its_save_needs(self):
        f = self.chat()
        out = self.remember(f, [{'kind': 'step', 'summary': FACT}, {'kind': 'constraint', 'summary': RULE}])
        self.assertTrue(out['ok'], out); self.assertEqual(len(out['data']['remembered']['records']), 2, out['data']['remembered'])
        self.assertIn('current_request_observer', self.given_to(f, 'checkpoint_task')[-1])
        plain = self.note(f, None); self.call(f); out = f.core.execute('checkpoint_task', plain); self.assertTrue(out['ok'], out)
        self.assertNotIn('current_request_observer', self.given_to(f, 'checkpoint_task')[-1], 'a plain checkpoint gains nothing')


class RememberUnderAGrantThroughTheServer(RememberThroughTheServer):
    PLUGIN = 'claude'
    HELPER = tidy_cases.TidyUpUnderAStandingGrant.HELPER
    GRANT = True


for _case in (RememberThroughTheServer, RememberUnderAGrantThroughTheServer):       # only this file's own tests
    for _name in [n for n in dir(_case) if n.startswith('test') and n != 'test_the_server_gives_a_checkpoint_that_remembers_what_its_save_needs']:
        setattr(_case, _name, None)
del _case, _name


if __name__ == '__main__':
    unittest.main()
