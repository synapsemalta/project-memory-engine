# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.1.0: the person changes, answers, deletes or erases a memory while the chat that saved it is still at work.

A request is completed on the proof of its saves, and until 8.1.0 a save was no proof any more once anything but the
request itself had changed its record. A click of the person in the control panel is such a change: correcting, ticking
off, deleting or erasing a memory, or answering a proposal, made the request that had saved it impossible to complete,
and the only way out for the chat was to save its own words again, over what the person did. From 8.1.0 the click counts
as what it is, the person's decision about a memory: the save keeps its proof, the evidence names what the person
changed, and nothing has to be saved again. Anything else that changed the record still blocks, as before.

Also here: erasing takes the words out of the receipts of the saves and leaves their ids, so that a tidy-up pass can
still be checked. Disposable stores and synthetic host contexts only; not desktop proof.
"""
import copy
import json
import sqlite3
import unittest
import uuid

import test_v804_saved_twice as twice
import test_v810_remember as remember_cases
from test_v700_person_review import REVIEW, SESSION

EXACT = 'exact_request_source_and_follow_up_verified'
PERSONS = 'saved_source_changed_by_the_person_afterwards'


class ClickHelpers:
    """The clicks of the control panel, on any of the stores the cases below make."""

    def core_of(self, f):
        return REVIEW.prepare_core(f.module, f.core.L, str(f.db))

    def where(self, f, kind, record_id):
        core = self.core_of(f)
        with core.connection(maintenance=True) as conn:
            head, payload = core._head(conn, kind, record_id)
            meta = f.module.metadata(conn)
        return core, dict(head), payload, {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch']}

    def click(self, f, kind, record_id, action, content=None):
        core, head, _, store = self.where(f, kind, record_id)
        return REVIEW.review(core, f.module, kind=kind, record_id=record_id, expected_version=head['current_version'],
                             expected_sha256=head['payload_sha256'], action=action, operation_id=str(uuid.uuid4()),
                             session=SESSION, actor='alex', content=content, **store)

    def erase(self, f, kind, record_id):
        core, _, _, store = self.where(f, kind, record_id)
        out = REVIEW.erase(core, f.module, kind=kind, record_id=record_id, session=SESSION, actor='alex', **store)
        self.assertTrue(out['erased'], out)
        return out

    def head_of(self, f, kind, record_id):
        return self.where(f, kind, record_id)[1:3]


class TheRequestsOwnResult(ClickHelpers, twice.SavedTwiceHelpers):
    """The record a request declared as its result, changed by the person."""
    OWN = ('task', twice.RECORD)
    CLICKS = (('edit', {'summary': twice.SUMMARY, 'text': 'Words of the person.'}, 'pending'), ('edit', {'summary': 'Other words', 'text': None}, 'pending'),
              ('done', None, 'done'), ('delete', None, 'deleted'))

    def proof(self, f, entries, status, versions=(1, 2)):
        entry = entries[self.first_action(f)]
        self.assertEqual((entry['status'], entry['reason'], entry['verified_outputs']), ('verified', PERSONS, [twice.OUTPUT]))
        self.assertEqual(entry['source_observation']['changed_by_the_person'],
                         [{'kind': 'task', 'id': twice.RECORD, 'version': versions[0], 'current_version': versions[1], 'status': status}])
        self.assertNotIn('replaced_records', entry['source_observation'])

    def test_a_click_before_the_request_is_completed(self):
        for action, content, status in self.CLICKS:
            with self.subTest(action=action, content=content):
                f = self.source_done(1); self.call(f, capture=True)
                was = self.head_of(f, *self.OWN)[0]['status']
                self.click(f, *self.OWN, action, content)
                self.proof(f, self.completed(f), was if action == 'edit' else status)
                # and what the person did is still so
                head, payload = self.head_of(f, *self.OWN)
                self.assertEqual((head['current_version'], payload['provenance']['review']['action']), (2, action))

    def test_a_click_while_the_completion_is_being_finished_and_one_afterwards(self):
        f = self.source_done(1); self.call(f, capture=True)
        done = self.complete_now(f); self.assertTrue(done['ok'], done)
        self.click(f, *self.OWN, 'edit', {'summary': twice.SUMMARY, 'text': 'Words of the person.'})
        self.drain(f, done['receipt_id'])
        self.assertEqual(self.read(f)['completion_state'], 'completed')
        self.click(f, *self.OWN, 'delete')
        data = self.read(f)
        self.assertEqual(data['completion_state'], 'completed', data.get('reason'))
        self.proof(f, {e['action_id']: e for e in data['evidence_reconciliation']}, 'deleted', (1, 3))

    def test_several_clicks_and_their_undo(self):
        f = self.source_done(1); self.call(f, capture=True)
        for action in ('done', 'undo', 'delete', 'restore', 'delete', 'undo'):
            self.click(f, *self.OWN, action)
        self.completed(f)
        self.assertEqual(self.head_of(f, *self.OWN)[0]['current_version'], 7)

    def test_with_search_vectors_on_and_the_first_one_still_waiting(self):
        for drained in (True, False):
            with self.subTest(drained=drained):
                f = self.fresh(1, True); saved = f.core.execute('commit_memory', f.h.source_request(f, task_fence=f.fence))
                self.assertTrue(saved['ok'], saved)
                if drained:
                    self.drain(f, saved['receipt_id'])
                self.prepare(f); self.call(f, capture=True)
                self.click(f, *self.OWN, 'edit', {'summary': twice.SUMMARY, 'text': 'Words of the person.'})
                self.drain(f, saved['receipt_id'])
                entry = self.completed(f)[self.first_action(f)]
                effects = {job['kind']: (job['effect'], job['effect_verified']) for job in entry['source_observation']['jobs']['items']}
                self.assertEqual(effects['embedding'], ('replaced_by_a_later_change', True))

    def test_the_chat_saves_it_again_after_the_click(self):
        # The person's words are version 2, the request's own later save is version 3: that save carries the proof.
        f = self.source_done(1); self.call(f, capture=True)
        self.click(f, *self.OWN, 'edit', {'summary': twice.SUMMARY, 'text': 'Words of the person.'})
        second = self.save_again(f, 2, 'Third state.')
        entries = self.completed(f)
        self.assertEqual((entries[self.first_action(f)]['reason'], entries[self.first_action(f)]['verified_outputs']), (twice.REPLACED, []))
        self.assertEqual((entries[second]['reason'], entries[second]['verified_outputs']), (EXACT, [twice.OUTPUT]))
        # and a click after that one
        self.click(f, *self.OWN, 'done')
        data = self.read(f); self.assertEqual(data['completion_state'], 'completed', data.get('reason'))

    def test_erased_while_the_request_is_open(self):
        f = self.source_done(1); self.call(f, capture=True)
        self.click(f, *self.OWN, 'delete'); self.erase(f, *self.OWN)
        entries = self.completed(f)
        entry = entries[self.first_action(f)]
        self.assertEqual((entry['status'], entry['reason'], entry['verified_outputs']), ('verified', PERSONS, [twice.OUTPUT]))
        self.assertEqual([(r['status'], r['erased']) for r in entry['source_observation']['changed_by_the_person']], [('deleted', True)])
        self.assertTrue(self.head_of(f, *self.OWN)[1]['provenance']['review']['erased'])

    def test_erased_before_its_search_vector_was_made(self):
        f = self.fresh(1, True); saved = f.core.execute('commit_memory', f.h.source_request(f, task_fence=f.fence))
        self.assertTrue(saved['ok'], saved)
        self.prepare(f); self.call(f, capture=True)
        self.click(f, *self.OWN, 'delete'); self.erase(f, *self.OWN)
        self.drain(f, saved['receipt_id'])
        entry = self.completed(f)[self.first_action(f)]
        self.assertEqual({job['kind']: (job['state'], job['effect_verified']) for job in entry['source_observation']['jobs']['items']}['embedding'],
                         ('obsolete', True))
        self.assertEqual(self.query(f, "SELECT COUNT(*) AS n FROM pm_vectors WHERE record_id='" + twice.RECORD + "'"), [{'n': 0}])

    def test_a_change_that_only_looks_like_the_persons_still_blocks(self):
        # The same new version with a receipt that no click of the panel wrote.
        for spoil in ("json_set(validation_manifest_json,'$.person_review',json('false'))",
                      "json_set(validation_manifest_json,'$.approval.method','chat')",
                      "json_set(validation_manifest_json,'$.before.version',7)"):
            with self.subTest(spoil=spoil):
                f = self.source_done(1); self.call(f, capture=True)
                out = self.click(f, *self.OWN, 'done')
                with sqlite3.connect(f.db) as conn:
                    for name in ('pm_write_authorized', 'pm_maintenance_authorized'):
                        conn.create_function(name, 0, lambda: 1)
                    conn.create_function('pm_writer_api_version', 0, lambda: 2)
                    conn.execute('UPDATE pm_commits SET validation_manifest_json=' + spoil + ' WHERE receipt_id=?', (out['receipt_id'],))
                refused = self.complete_now(f)
                self.assertFalse(refused['ok'], refused)
                self.assertEqual(refused['error']['code'], 'COMPLETION_EVIDENCE_INCOMPLETE')


class WhatAPassSaved(ClickHelpers, twice.SavedTwiceHelpers):
    """Records a tidy-up pass made under the request: a fact, and a rule that waits for the person."""

    def passed(self):
        f = self.in_pass(3)
        out = self.dispose(f, [self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'rejected')])
        self.assertTrue(out['ok'], out)
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        return f, {r['kind']: r['id'] for r in out['data']['saved']['records']}

    def test_the_person_answers_the_proposal_and_corrects_the_fact_before_the_chat_is_done(self):
        for answer in ('accept', 'decline'):
            with self.subTest(answer=answer):
                f, made = self.passed()
                self.click(f, 'constraint', made['constraint'], answer)
                self.click(f, 'step', made['step'], 'edit', {'summary': 'The weekly batch is built on Tuesdays.'})
                read = self.finish_request(f)
                self.assertEqual(read['data']['completion_state'], 'completed', read['data'].get('reason'))
                self.assertEqual(self.head_of(f, 'constraint', made['constraint'])[0]['status'], 'accepted' if answer == 'accept' else 'rejected')
                self.assertEqual(self.content(f, made['step'])['content']['summary'], 'The weekly batch is built on Tuesdays.')

    def waiting(self):
        """The same pass, but the search model was still loading: what it saved could not be read back yet."""
        f = self.in_pass(3, provider=True); working = f.core.provider
        def slow(texts, identity, timeout):
            raise TimeoutError('fixture: the search model is still loading')
        f.core.provider = slow
        out = self.dispose(f, [self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'rejected')])
        self.assertTrue(out['ok'], out); self.assertFalse(out['data']['saved']['read_back_verified'])
        f.core.provider = working
        # (Fixture: the job's wait before its next try is over.)
        self.corrupt(f.core.db, "UPDATE pm_jobs SET available_at_ms=0 WHERE kind='embedding' AND state='retry_wait'")
        return f, {r['kind']: r['id'] for r in out['data']['saved']['records']}

    def test_the_person_is_faster_than_the_read_back_of_the_pass(self):
        for wipe in (False, True):
            with self.subTest(erased=wipe):
                f, made = self.waiting()
                self.click(f, 'constraint', made['constraint'], 'accept')
                if wipe:
                    self.click(f, 'step', made['step'], 'delete'); self.erase(f, 'step', made['step'])
                else:
                    self.click(f, 'step', made['step'], 'edit', {'summary': 'The weekly batch is built on Tuesdays.'})
                ended = self.end(f); self.assertTrue(ended['ok'], ended)
                self.assertEqual({n['disposition'] for n in self.notes(f).values()}, {'read_back', 'rejected'})
                read = self.finish_request(f)
                self.assertEqual(read['data']['completion_state'], 'completed', read['data'].get('reason'))
                self.assertEqual(self.head_of(f, 'constraint', made['constraint'])[0]['status'], 'accepted')

    def test_the_person_is_faster_than_the_rest_of_an_interrupted_call(self):
        # The records are saved, then the process ends; the person has already answered when the call is sent again.
        for name, mode in (('m2_source_after_commit', None), ('pm65_promotion_ledger_written', None),
                           ('pm65_consolidation_control_committed', 'consolidation_repair'),
                           ('pm65_consolidation_control_committed', 'consolidation_follow_up'), ('pm65_dispositions_written', None)):
            with self.subTest(point=name, mode=mode):
                f = self.in_pass(3); seen = []
                request = self.base(f, items=[self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'rejected')])

                def stop(event, core, details, name=name, mode=mode, seen=seen):
                    if event == name and (mode is None or details.get('mode') == mode) and not seen:
                        seen.append(event); raise SystemExit('fixture: the process ended here')
                f.core.fault_hook = stop; self.call(f)
                try:
                    with self.assertRaises(SystemExit):
                        f.core.execute('consolidation_disposition', request)
                finally:
                    f.core.fault_hook = None
                self.assertEqual(seen, [name])
                made = {r['kind']: r['record_id'] for r in self.records(f)}
                self.click(f, 'constraint', made['constraint'], 'decline'); self.click(f, 'step', made['step'], 'delete')
                self.call(f); out = f.core.execute('consolidation_disposition', {**request, 'request_id': str(uuid.uuid4())})
                self.assertTrue(out['ok'], out); self.assertTrue(out['data']['saved']['read_back_verified'])
                self.assertEqual({r['kind']: r['id'] for r in out['data']['saved']['records']}, made)
                self.assertEqual((self.saves(f), len(self.records(f))), (1, 2))
                ended = self.end(f); self.assertTrue(ended['ok'], ended)
                read = self.finish_request(f)
                self.assertEqual(read['data']['completion_state'], 'completed', read['data'].get('reason'))
                self.assertEqual({r['kind']: r['status'] for r in self.records(f)}, {'constraint': 'rejected', 'step': 'deleted'})

    def test_what_the_person_erased_leaves_the_pass_readable(self):
        f, made = self.passed()
        for kind, record_id in made.items():
            self.click(f, kind, record_id, 'delete'); self.erase(f, kind, record_id)
        self.assertEqual(len(self.read_queue(f)), 3, 'the queue is still served')
        read = self.finish_request(f)          # with consolidation "done": every pass of this chat is checked again
        self.assertEqual(read['data']['completion_state'], 'completed', read['data'].get('reason'))
        for kind, record_id in made.items():
            self.assertEqual(self.head_of(f, kind, record_id)[0]['status'], 'deleted')

    def test_erasing_leaves_the_ids_in_the_receipts(self):
        f, made = self.passed()
        find = "SELECT receipt_id,validation_manifest_json,result_json FROM pm_commits WHERE operation_type IN ('commit_memory','promote_task_checkpoint')"
        before = {r['receipt_id']: r for r in self.query(f, find)}
        words = self.content(f, made['step'])['content']
        self.click(f, 'step', made['step'], 'delete'); self.erase(f, 'step', made['step'])
        changed = 0
        for row in self.query(f, find):
            for column in ('validation_manifest_json', 'result_json'):
                was, now = json.loads(before[row['receipt_id']][column]), json.loads(row[column])
                for pin, old in zip(now.get('expected_jobs') or [], was.get('expected_jobs') or []):
                    if old['kind'] == 'embedding' and old['target']['id'] == made['step']:
                        self.assertEqual(pin['payload'], {'text': REVIEW.ERASED}); changed += 1
                        pin['payload'] = old['payload']
                self.assertEqual(now, was, 'nothing else of a receipt changed')
        self.assertEqual(changed, 1)
        self.assertNotIn(words['summary'], json.dumps(self.query(f, find)))


class WhatRememberSaved(ClickHelpers, remember_cases.RememberHelpers):
    """Facts a chat saved with its checkpoint, under the request it is still working on."""

    def test_the_person_changes_them_and_the_request_still_completes(self):
        f = self.chat(lease=True)
        out = self.remember(f, [{'kind': 'step', 'summary': remember_cases.FACT, 'details': 'Said while the sheet was checked.'},
                                {'kind': 'task', 'summary': 'Ask the supplier for the new price list'},
                                {'kind': 'artifact', 'summary': 'The price list of 2025', 'path': 'lists/prices-2025.pdf'},
                                {'kind': 'constraint', 'summary': remember_cases.RULE}])
        self.assertTrue(out['ok'], out)
        made = {r['kind']: r['id'] for r in out['data']['remembered']['records']}
        self.click(f, 'step', made['step'], 'edit', {'summary': 'The weekly batch is built on Tuesdays.'})
        self.click(f, 'task', made['task'], 'done')
        self.click(f, 'constraint', made['constraint'], 'accept')
        self.click(f, 'artifact', made['artifact'], 'delete'); self.erase(f, 'artifact', made['artifact'])
        said = self.seen(f)
        self.assertTrue(REVIEW.sweep(self.core_of(f), f.module))
        with sqlite3.connect(f.db) as conn:
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        held = f.db.read_bytes()
        self.assertIn(b'new price list', held)
        for words in (b'prices-2025', b'The price list of 2025'):
            self.assertNotIn(words, held, 'the erased words are in no plan, receipt or job of the save either')
        self.assertEqual({(r['kind'], r['status']) for save in said for r in save.get('changed_by_the_person', [])},
                         {('step', 'recorded'), ('task', 'done'), ('constraint', 'accepted'), ('artifact', 'deleted')})
        self.assertEqual({save['status'] for save in said}, {'verified'})

    def test_the_person_is_faster_than_the_checkpoint_of_an_interrupted_call(self):
        f = self.chat(); note = self.note(f, [{'kind': 'step', 'summary': remember_cases.FACT}, {'kind': 'constraint', 'summary': remember_cases.RULE}])
        kept = f.core.fault_hook

        def stop(point, *rest):
            if point == 'm2_checkpoint_authority_validated':
                raise RuntimeError('stopped here by the test')
            return kept(point, *rest) if kept else None
        f.core.fault_hook = stop
        self.call(f); out = f.core.execute('checkpoint_task', copy.deepcopy(note)); f.core.fault_hook = kept
        self.assertFalse(out['ok'], out)
        made = {r['kind']: r['record_id'] for r in self.records(f)}
        self.click(f, 'constraint', made['constraint'], 'accept'); self.click(f, 'step', made['step'], 'delete')
        self.call(f); out = f.core.execute('checkpoint_task', copy.deepcopy(note)); self.assertTrue(out['ok'], out)
        self.assertEqual({r['kind']: r['id'] for r in out['data']['remembered']['records']}, made)
        self.assertEqual({r['kind']: r['status'] for r in self.records(f)}, {'constraint': 'accepted', 'step': 'deleted'})

    def seen(self, f):
        """What a fresh read finds for each save of the request, once its follow-up ran."""
        for row in self.query(f, "SELECT receipt_id FROM pm_commits WHERE operation_type IN ('commit_memory','promote_task_checkpoint')"):
            self.drain(f, row['receipt_id'])
        self.call(f)
        request = {k: v for k, v in self.note(f, None).items() if k not in ('payload', 'remember', 'operation_id', 'task_fence')}
        out = f.core.execute('resume_task', {**request, 'budget': {'max_bytes': 262144}})
        return [item['observations'][0] for item in out['data']['source_reservation_observations'] if item.get('observations')]


if __name__ == '__main__':
    unittest.main()
