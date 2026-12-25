# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.4: a request that saves the same record more than once can be completed.

Until 8.0.3 completion asked of every save of a request that its record still be at the exact version that save
wrote. A request that saved a record and later saved it again (a status record that moves on with the work) could
therefore never complete: its earlier save read as "no longer the current exact version", although the request
itself had replaced it, and with search vectors on the earlier version's vector was gone as well. Found in a live
chat whose request had saved one record three times.

From 8.0.4 an earlier save counts as replaced when every later version of its record was written by a save of
this same request; the latest save then carries the proof and is checked as before. A record that anything else
changed still blocks completion. Disposable stores and synthetic host contexts only; not desktop proof.
"""
import copy
import uuid

import test_v801_tidy_up as tidy
import test_v620_m2_capture as capture_cases

OUTPUT, RECORD = 'batch-manifest', 'WEEK-SOURCE'
SUMMARY = 'Weekly batch 21–27 September 2026'
REPLACED = 'saved_source_replaced_by_a_later_save_of_this_request'


class SavedTwiceHelpers(tidy.TidyUpHelpers):
    def first_action(self, f):
        return f.source_plan['action']['action_id']

    def planned_update(self, f):
        body = f.h.current(f)['request']
        return {'action_id': 'ACT-' + str(uuid.uuid4()), 'action_type': 'source_operation', 'output_refs': [OUTPUT],
                'condition_refs': [c['condition_id'] for c in body['completion_conditions']],
                'original_operation_id': str(uuid.uuid4()), 'external_key': None, 'may_external_effect': False,
                'expected': {'workflow_id': body['workflow_id'], 'date_scope': body['date_scope'], 'scope': body['scope'],
                             'outputs': {OUTPUT: {'summary': SUMMARY}}}}

    def save_again(self, f, version, text, *, drain=True):
        """One more save of the request's record: a new planned action, then the commit that updates the record."""
        action = self.planned_update(f)
        self.prepare_here(f); self.call(f)
        planned = f.core.execute('request_plan_action', self.base(f, action=action)); self.assertTrue(planned['ok'], planned)
        self.call(f)
        saved = f.core.execute('commit_memory', self.base(
            f, operation_id=action['original_operation_id'], context_id=f.source_context, action_id=action['action_id'],
            expected_observation_revision=0,
            mutations=[{'action': 'update', 'kind': 'task', 'id': RECORD, 'expected_version': version,
                        'content': {'summary': SUMMARY, 'next_action': text}}],
            output_records={OUTPUT: [{'kind': 'task', 'id': RECORD}]}, wait_for='saved'))
        self.assertTrue(saved['ok'], saved); f.last_receipt = saved['receipt_id']
        if drain:
            self.drain(f, saved['receipt_id'])
        return action['action_id']

    def complete_now(self, f):
        self.prepare_here(f); self.call(f)
        return f.core.execute('request_complete', self.complete(f, consolidation='deferred'))

    def read(self, f):
        self.call(f)
        request = {k: v for k, v in self.base(f).items() if k not in {'operation_id', 'active_request_ref', 'task_fence'}}
        return f.core.execute('resume_task', {**request, 'budget': {'max_bytes': 262144}})['data']

    def observed(self, f):
        """What a fresh read finds for each save of the selected request: {action: its one observation}."""
        return {item['action_id']: item['observations'][0] for item in self.read(f)['source_reservation_observations']
                if item.get('observations')}

    def completed(self, f):
        done = self.complete_now(f); self.assertTrue(done['ok'], done)
        self.drain(f, done['receipt_id'])
        data = self.read(f); self.assertEqual(data['completion_state'], 'completed', data.get('reason'))
        return {entry['action_id']: entry for entry in data['evidence_reconciliation']}


class ARequestThatSavesItsRecordAgain(SavedTwiceHelpers):
    def test_one_save_completes_as_before(self):
        f = self.source_done(1); self.call(f, capture=True)
        entries = self.completed(f)
        self.assertEqual(entries[self.first_action(f)]['verified_outputs'], [OUTPUT])
        self.assertEqual(entries[self.first_action(f)]['reason'], 'exact_request_source_and_follow_up_verified')
        self.assertNotIn('replaced_records', entries[self.first_action(f)]['source_observation'])

    def test_a_save_and_one_update_complete(self):
        f = self.source_done(1); self.call(f, capture=True)
        second = self.save_again(f, 1, 'Second state.')
        entries = self.completed(f)
        first = entries[self.first_action(f)]
        # The earlier save is accounted for, proves nothing any more and says what replaced it.
        self.assertEqual((first['status'], first['reason'], first['verified_outputs']), ('verified', REPLACED, []))
        self.assertEqual(first['source_observation']['replaced_records'],
                         [{'kind': 'task', 'id': RECORD, 'version': 1, 'current_version': 2}])
        # The latest save carries the proof, checked as every save always was.
        self.assertEqual((entries[second]['status'], entries[second]['verified_outputs']), ('verified', [OUTPUT]))
        self.assertEqual(entries[second]['reason'], 'exact_request_source_and_follow_up_verified')
        self.assertNotIn('replaced_records', entries[second]['source_observation'])

    def test_a_save_and_two_updates_complete(self):
        f = self.source_done(1); self.call(f, capture=True)
        second = self.save_again(f, 1, 'Second state.'); third = self.save_again(f, 2, 'Third state.')
        entries = self.completed(f)
        for action, version in ((self.first_action(f), 1), (second, 2)):
            self.assertEqual((entries[action]['status'], entries[action]['reason'], entries[action]['verified_outputs']),
                             ('verified', REPLACED, []))
            self.assertEqual(entries[action]['source_observation']['replaced_records'],
                             [{'kind': 'task', 'id': RECORD, 'version': version, 'current_version': 3}])
        self.assertEqual(entries[third]['verified_outputs'], [OUTPUT])

    def test_the_same_with_search_vectors_on(self):
        # A save deletes the record's earlier vector, so the earlier save's own vector cannot be found again.
        f = self.source_done(1, provider=True); self.call(f, capture=True)
        second = self.save_again(f, 1, 'Second state.')
        entries = self.completed(f)
        first = entries[self.first_action(f)]
        self.assertEqual((first['status'], first['reason']), ('verified', REPLACED))
        effects = {job['kind']: job['effect'] for job in first['source_observation']['jobs']['items']}
        self.assertEqual(effects['embedding'], 'replaced_by_a_later_save')
        self.assertEqual({job['kind']: job['effect'] for job in entries[second]['source_observation']['jobs']['items']}['embedding'],
                         'verified_current_vector')

    def test_the_same_when_the_earlier_vector_job_runs_after_the_later_save(self):
        # The first save's follow-up is still waiting when the record is saved again. Its vector job then finds the
        # record changed and ends as obsolete: no vector of the earlier version was ever written.
        f = self.fresh(1, True); saved = f.core.execute('commit_memory', f.h.source_request(f, task_fence=f.fence))
        self.assertTrue(saved['ok'], saved); f.source_receipt = saved['receipt_id']; self.prepare(f)
        self.call(f, capture=True)
        second = self.save_again(f, 1, 'Second state.', drain=False)
        self.drain(f, f.last_receipt); self.drain(f, f.source_receipt)
        entries = self.completed(f)
        first = entries[self.first_action(f)]
        self.assertEqual((first['status'], first['reason'], first['verified_outputs']), ('verified', REPLACED, []))
        job = {job['kind']: job for job in first['source_observation']['jobs']['items']}['embedding']
        self.assertEqual((job['state'], job['effect'], job['effect_verified']), ('obsolete', 'replaced_by_a_later_save', True))
        self.assertEqual({job['kind']: job['effect'] for job in entries[second]['source_observation']['jobs']['items']}['embedding'],
                         'verified_current_vector')
        self.assertEqual(entries[second]['verified_outputs'], [OUTPUT])

    def test_a_finished_request_that_is_revised_and_saves_its_record_again_completes_again(self):
        f = self.source_done(1); self.call(f, capture=True)
        self.completed(f)
        # A new message revises the finished request; the chat saves the same record again and completes again.
        cap = capture_cases.CaptureTests(); cap.observe(f)
        body = {key: copy.deepcopy(value) for key, value in f.h.current(f)['request'].items()
                if key in ('request_format', 'active_request_id', 'workflow_id', 'objective', 'date_scope', 'scope',
                           'required_outputs', 'completion_conditions')}
        body['objective'] += ' Then note the totals.'
        self.call(f)
        revised = f.core.execute('request_capture', {**cap.capture_request(f, mode='revise', rid=f.active_request_id, body=body),
                                                     'task_fence': f.fence})
        self.assertTrue(revised['ok'], revised)
        self.assertEqual(f.h.current(f)['request']['lifecycle'], 'active')
        second = self.save_again(f, 1, 'After the revision.')
        entries = self.completed(f)
        self.assertEqual(entries[second]['verified_outputs'], [OUTPUT])


class WhatStillBlocks(SavedTwiceHelpers):
    def test_a_record_that_another_request_changed_still_blocks_completion(self):
        f = self.source_done(1); self.call(f, capture=True)
        first = f.active_request_id
        # Another request of the same chat saves the record that the first request's output rests on.
        cap = capture_cases.CaptureTests(); cap.observe(f)
        body = cap.body(f); body['required_outputs'] = [OUTPUT]
        body['completion_conditions'] = copy.deepcopy(f.h.current(f)['request']['completion_conditions'])
        self.call(f)
        captured = f.core.execute('request_capture', {**cap.capture_request(f, mode='additional', body=body, select_new=True),
                                                      'task_fence': f.fence})
        self.assertTrue(captured['ok'], captured); f.active_request_id = body['active_request_id']
        self.assertEqual(f.h.current(f)['ref']['id'], body['active_request_id'])
        self.save_again(f, 1, 'Changed by another request.')
        # Back to the first request: its save is no longer the record's current version, and not by its own doing.
        state = cap.status(f)['data']; self.call(f)
        selected = f.core.execute('request_select', cap.req(
            f, operation_id=str(uuid.uuid4()), context_generation=f.identity['context_generation'],
            active_request_ref=f.h.current(f, first)['ref'], selected=True, task_fence=f.fence,
            expected_input_revision=state['input_revision'], expected_binding_revision=state['binding_revision']))
        self.assertTrue(selected['ok'], selected); f.active_request_id = first
        self.call(f, capture=True)                       # the turn that goes back to the first request
        self.prepare_here(f); self.call(f)
        before = self.sqlstate(f); refused = f.core.execute('request_complete', self.complete(f, consolidation='deferred'))
        self.assertFalse(refused['ok'], refused); self.assertEqual(refused['error']['code'], 'COMPLETION_EVIDENCE_INCOMPLETE')
        self.assertEqual(before, self.sqlstate(f))                    # the refusal wrote nothing
        seen = self.observed(f)[self.first_action(f)]
        self.assertEqual((seen['status'], seen['verified_outputs']), ('known_commit_evidence_incomplete', []))
        self.assertNotIn('replaced_records', seen)

    def test_the_latest_save_is_checked_as_before(self):
        # Its own follow-up is left waiting: it proves nothing yet, whatever the earlier save reads as.
        f = self.source_done(1); self.call(f, capture=True)
        second = self.save_again(f, 1, 'Second state.', drain=False)
        seen = self.observed(f)
        self.assertEqual((seen[second]['status'], seen[second]['verified_outputs']), ('source_committed_follow_up_pending', []))
        self.assertEqual((seen[self.first_action(f)]['reason'], seen[self.first_action(f)]['verified_outputs']), (REPLACED, []))


if __name__ == '__main__':
    import unittest
    unittest.main()
