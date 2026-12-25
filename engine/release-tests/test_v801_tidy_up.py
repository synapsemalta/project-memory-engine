# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.1: a tidy-up pass saves what lasts (memory_v801_tidy_up, the disposition call).

Until 8.0.0 a pass could only keep or drop checkpoint notes: the written steps named no call that makes a lasting
record, and the route that could only took records under an output the request had declared. From 8.0.1 the
disposition call takes "promote" (a step, a task or an artifact, saved as a lasting record) and "propose" (a decision
or a rule, saved as proposed for the person), and the engine makes the calls of the guarded save route itself.
Disposable stores, synthetic host contexts and labelled fault hooks only; not desktop proof.
"""
import copy
import json
import uuid

from test_v620_m1 import M1Fixture
import test_v650_consolidation_completion as completion_cases
import test_routine_save_641 as routine_cases
import test_v620_m2_full_recovery as recovery_cases
import test_v662_claude_code_saving as claude_cases
import test_v668_priority_integration as priority_cases

TIDY_OUTPUT = 'memory-tidy-up'


class TidyUpHelpers(M1Fixture):
    for _name, _fn in vars(completion_cases.ConsolidationCompletionTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    HELPER = routine_cases.RoutineSaveTests      # a chat with its own turn identity (host_session_key codex:...)
    GRANT = False

    def fresh(self, count=5, provider=False, *, max_items_per_pass=None):
        """The batch tests' fixture, built for this class's kind of chat."""
        h = self.HELPER(); self.addCleanup(h.doCleanups); f = h.ready(provider=provider); f.h = h
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  v65_consolidation_enabled: true\n')
            if max_items_per_pass is not None:
                stream.write('  consolidation_max_items_per_pass: ' + str(max_items_per_pass) + '\n')
        ready = f.core.execute('prepare_context', h.prepare_request(f)); self.assertTrue(ready['ok'], ready)
        claim = f.core.execute('task_claim', h.request(f, context_id=ready['data']['context_id'], task_id='TASK-A',
                                                      expected_fence=0, lease_seconds=600)); self.assertTrue(claim['ok'], claim)
        f.fence = claim['data']['fence']; self.prepare(f)
        cp = recovery_cases.FullRecoveryTests.checkpoint_request(h, f)
        cp.update(task_fence=f.fence); cp['payload']['evidence'] = ['Observation ' + str(i) for i in range(count - 1)]
        saved = f.core.execute('checkpoint_task', cp); self.assertTrue(saved['ok'], saved); f.saved = saved
        self.read_queue(f)
        self.assertEqual(len(f.items), count)
        return f

    def setting(self, f, line):
        text = (f.memory / 'config.yaml').read_text()
        (f.memory / 'config.yaml').write_text(text.replace('  v65_consolidation_enabled: true\n',
                                                           '  v65_consolidation_enabled: true\n  ' + line + '\n'))

    def read_queue(self, f):
        f.items = []; cursor = None
        for _ in range(40):
            request = self.base(f, **({'cursor': cursor} if cursor else {})); request.pop('operation_id'); request.pop('task_fence')
            out = f.core.execute('consolidation_queue', request); self.assertTrue(out['ok'], out)
            f.items.extend(out['data']['items']); cursor = out['data']['next_cursor']
            if cursor is None:
                break
        return f.items

    def call(self, f, capture=False):
        """What one call of this kind of chat has: no confirmation form; its own turn's identity, or the project's
        standing grant. `capture`: a new message of the person arrived and was filed as changing nothing."""
        f.core.recovery_input_attestor = None
        if self.GRANT:
            if capture:
                f.h.capture_current(f)
            if getattr(f, 'grant_off', False):
                f.h.revoke(f)
            else:
                f.grant_id = f.h.grant(f, grant_id=getattr(f, 'grant_id', None))['grant_id']     # one observer per call
        else:
            f.h.native(f, turn='tidy-up-turn', capture=capture)

    def prepare_here(self, f):
        self.call(f)
        out = f.core.execute('prepare_context', f.h.prepare_request(f, task_fence=f.fence, input_mode='current_request'))
        self.assertTrue(out['ok'], out); f.source_context = out['data']['context_id']
        return out

    def in_pass(self, count=5, provider=False):
        """A chat whose request's own output is saved, with `count` notes waiting, inside an open pass."""
        f = self.source_done(count, provider) if provider else self.source_done(count)
        self.call(f, capture=True); self.prepare_here(f); self.read_queue(f)
        self.call(f); self.begin(f)
        return f

    def source_done(self, count=1, provider=False):
        f = self.fresh(count, provider); saved = f.core.execute('commit_memory', f.h.source_request(f, task_fence=f.fence))
        self.assertTrue(saved['ok'], saved); f.source_receipt = saved['receipt_id']
        self.drain(f, saved['receipt_id']); self.prepare(f); return f

    def choice(self, note, disposition, **more):
        return {**{k: note[k] for k in ('checkpoint_id', 'payload_sha256', 'origin_key')},
                'expected_revision': note.get('decision_revision', 0), 'disposition': disposition,
                'reason': 'Sorted in the tidy-up pass.', **more}

    def promote(self, note, summary='The weekly batch is built on Mondays.', kind='step', **more):
        extra = {k: more.pop(k) for k in ('origins',) if k in more}
        return self.choice(note, 'promote', promote={'kind': kind, 'summary': summary, **more}, **extra)

    def propose(self, note, summary='Never send a batch before the person has read it.', kind='constraint', **more):
        extra = {k: more.pop(k) for k in ('origins',) if k in more}
        return self.choice(note, 'propose', propose={'kind': kind, 'summary': summary, **more}, **extra)

    def dispose(self, f, items, **changes):
        self.call(f)
        return f.core.execute('consolidation_disposition', self.base(f, items=items, **changes))

    def end(self, f, disposition='done'):
        self.call(f)
        return f.core.execute('consolidation_end', self.base(f, pass_id=f.pass_id, disposition=disposition, reason='Every note has a decision.'))

    def finish_request(self, f):
        self.prepare_here(f); self.call(f)
        done = f.core.execute('request_complete', self.complete(f, consolidation='done'))
        self.assertTrue(done['ok'], done)
        self.drain(f, done['receipt_id']); self.call(f)
        request = {k: v for k, v in self.base(f).items() if k not in {'operation_id', 'active_request_ref', 'task_fence'}}
        read = f.core.execute('resume_task', {**request, 'budget': {'max_bytes': 65536}}); self.assertTrue(read['ok'], read)
        return read

    def records(self, f):
        rows = self.query(f, "SELECT kind,record_id,current_version,status,authority,required_candidate FROM pm_records "
                             "WHERE record_id NOT LIKE 'REQ-%' AND record_id!='WEEK-SOURCE' ORDER BY kind,record_id")
        return rows

    def content(self, f, record_id):
        return json.loads(self.query(f, 'SELECT payload_json FROM pm_versions WHERE record_id=? ORDER BY version DESC LIMIT 1',
                                     (record_id,))[0]['payload_json'])

    def notes(self, f):
        return {row['origin_key']: row for row in self.query(
            f, "SELECT origin_key,disposition,batch_operation_id,record_refs_json FROM pm65_consolidation_items "
               "WHERE category='candidate'", plane='continuity')}

    def saves(self, f):
        return len(self.query(f, "SELECT 1 FROM pm_commits WHERE operation_type='promote_task_checkpoint'"))


class TidyUpPromotes(TidyUpHelpers):
    def test_one_call_promotes_proposes_keeps_and_drops_and_the_request_still_completes(self):
        f = self.in_pass(5); before = f.h.current(f)['ref']
        out = self.dispose(f, [self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'kept_provisional'),
                               self.choice(f.items[3], 'rejected'), self.choice(f.items[4], 'superseded')])
        self.assertTrue(out['ok'], out); data = out['data']
        self.assertTrue(data['durable_promotion']); self.assertFalse(data['provisional'])
        # One receipt names the records made, and hands back the request reference the next call needs.
        saved = data['saved']
        self.assertEqual([(r['kind'], r['status']) for r in saved['records']], [('constraint', 'proposed'), ('step', 'recorded')])
        self.assertEqual((saved['notes_promoted'], saved['notes_proposed']), (1, 1)); self.assertTrue(saved['read_back_verified'])
        self.assertIn('applies only after they accept', saved['proposed_note'])
        self.assertEqual(data['active_request_ref'], f.h.current(f)['ref'])
        self.assertEqual(data['active_request_ref']['record_version'], before['record_version'] + 1)
        self.assertEqual({x['disposition'] for x in data['items']}, {'promoted', 'proposed', 'kept_provisional', 'rejected', 'superseded'})
        stored = json.loads(self.query(f, 'SELECT result_json FROM pm_continuity_receipts WHERE receipt_id=?',
                                       (out['receipt_id'],), plane='continuity')[0]['result_json'])
        self.assertEqual(stored['data']['saved'], saved)
        # The records: a fact as a lasting record, a rule as proposed (it does not apply).
        by_kind = {r['kind']: r for r in self.records(f)}
        self.assertEqual((by_kind['step']['status'], by_kind['step']['authority']), ('recorded', 'reference'))
        self.assertEqual((by_kind['constraint']['status'], by_kind['constraint']['authority'], by_kind['constraint']['required_candidate']),
                         ('proposed', 'provisional', 0))
        step = self.content(f, by_kind['step']['record_id'])
        self.assertEqual(step['content']['summary'], 'The weekly batch is built on Mondays.')
        self.assertEqual(step['content']['details'], 'Observation 0')          # the note's own words stay with the record
        self.assertEqual(step['evidence_refs'][0]['checkpoint_id'], f.items[0]['checkpoint_id'])
        self.assertEqual(self.content(f, by_kind['constraint']['record_id'])['content']['body'], 'Observation 1')
        # The same guarded route as before, call for call: its receipts are all there, once each.
        kinds = [r['operation_type'] for r in self.query(f, 'SELECT operation_type FROM pm_continuity_receipts ORDER BY rowid', plane='continuity')]
        self.assertEqual(kinds[-5:], ['checkpoint_task', 'consolidation_plan', 'consolidation_repair', 'consolidation_follow_up',
                                      'consolidation_disposition'])
        self.assertEqual(self.saves(f), 1)
        self.assertEqual(len(self.query(f, 'SELECT 1 FROM checkpoint_promotions')), 2)
        notes = self.notes(f)
        self.assertEqual(sorted(n['disposition'] for n in notes.values()), ['kept_provisional', 'read_back', 'read_back', 'rejected', 'superseded'])
        # The pass ends as done and says what it did; the request completes with consolidation done.
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertEqual(ended['data']['counts'], {'promoted': 1, 'proposed': 1, 'kept': 1, 'dropped': 2, 'left': 0, 'records': 2})
        self.assertIn('1 saved as lasting memory, 1 proposed', ended['data']['summary'])
        read = self.finish_request(f)
        self.assertEqual(read['data']['completion_state'], 'completed', read)
        # (The completion's own inventory also counts the five copies the pass's anchor carries, as kept.)
        self.assertEqual(read['data']['consolidation']['dispositions'], {'kept_provisional': 6, 'read_back': 2, 'rejected': 1, 'superseded': 1})

    def test_what_was_promoted_is_found_as_saved_memory_and_no_longer_offered_as_an_unsorted_note(self):
        f = self.in_pass(3)
        fact = 'The supplier invoices are archived in the ledger folder every quarter.'
        out = self.dispose(f, [self.promote(f.items[0], fact), self.choice(f.items[1], 'kept_provisional'), self.choice(f.items[2], 'kept_provisional')])
        self.assertTrue(out['ok'], out)
        tree = self.query(f, "SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        found = f.core.execute('search_memory', {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
                                                'worktree_id': 'WT-main', 'expected_worktree_sha256': f.core._worktree_fingerprint(tree),
                                                'query': 'supplier invoices archived ledger quarter', 'max_records': 8})
        self.assertTrue(found['ok'], found)
        relevant = [x['id'] for x in found['data']['relevant']]
        self.assertIn(out['data']['saved']['records'][0]['id'], relevant)
        texts = [x['note'] for x in (found['data'].get('provisional_notes') or {}).get('items', [])]
        self.assertNotIn('Observation 0', texts)     # the note itself is sorted; the anchor's copy of it is not offered

    def test_several_notes_that_say_the_same_go_into_one_record(self):
        f = self.in_pass(5)
        out = self.dispose(f, [self.promote(f.items[0], 'Batches are checked twice before they leave.',
                                            origins=[f.items[1]['origin_key'], f.items[2]['origin_key']]),
                               self.choice(f.items[3], 'kept_provisional'), self.choice(f.items[4], 'kept_provisional')])
        self.assertTrue(out['ok'], out); saved = out['data']['saved']
        self.assertEqual(len(saved['records']), 1); self.assertEqual(saved['notes_promoted'], 3)
        made = [x for x in out['data']['items'] if x['disposition'] == 'promoted']
        self.assertEqual({x['origin_key'] for x in made}, {f.items[i]['origin_key'] for i in range(3)})
        self.assertEqual({x['record']['id'] for x in made}, {saved['records'][0]['id']})
        notes = self.notes(f)
        refs = {json.loads(notes[f.items[i]['origin_key']]['record_refs_json'])[0]['id'] for i in range(3)}
        self.assertEqual(refs, {saved['records'][0]['id']})
        # The record keeps what each of its notes said.
        self.assertEqual(self.content(f, saved['records'][0]['id'])['content']['details'], 'Observation 0\nObservation 1\nObservation 2')
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertEqual(ended['data']['counts'], {'promoted': 3, 'proposed': 0, 'kept': 2, 'dropped': 0, 'left': 0, 'records': 1})

    def test_a_task_an_artifact_a_decision_and_chosen_ids(self):
        f = self.in_pass(4)
        out = self.dispose(f, [self.promote(f.items[0], 'Ask the supplier for the missing March invoice.', kind='task',
                                            next_action='Write to the supplier.', id='TASK-MARCH-INVOICE'),
                               self.promote(f.items[1], 'The quarterly ledger export.', kind='artifact', path='ledger/2026-q3.csv'),
                               self.propose(f.items[2], 'Invoices are archived by quarter.', kind='decision',
                                            body='Agreed while closing the third quarter.', rationale='One folder per quarter is easy to audit.'),
                               self.choice(f.items[3], 'kept_provisional')])
        self.assertTrue(out['ok'], out)
        rows = {r['kind']: r for r in self.records(f)}
        self.assertEqual(rows['task']['record_id'], 'TASK-MARCH-INVOICE'); self.assertEqual(rows['task']['status'], 'pending')
        self.assertEqual(self.content(f, 'TASK-MARCH-INVOICE')['content'], {'summary': 'Ask the supplier for the missing March invoice.',
                                                                            'next_action': 'Write to the supplier.'})
        self.assertEqual(rows['artifact']['status'], 'registered')
        self.assertEqual(self.content(f, rows['artifact']['record_id'])['content']['description'], 'The quarterly ledger export.')
        self.assertEqual((rows['decision']['status'], rows['decision']['authority']), ('proposed', 'provisional'))
        decision = self.content(f, rows['decision']['record_id'])['content']
        self.assertEqual((decision['body'], decision['rationale']), ('Agreed while closing the third quarter.', 'One folder per quarter is easy to audit.'))

    def test_propose_never_yields_an_accepted_record(self):
        f = self.in_pass(3)
        for word in ('status', 'authority', 'accepted'):
            bad = self.propose(f.items[0]); bad['propose'][word] = 'accepted'
            refused = self.dispose(f, [bad]); self.assertFalse(refused['ok'], refused)
            self.assertEqual(refused['error']['code'], 'VALIDATION_ERROR')
        # A decision or a rule cannot be promoted, only proposed; a step cannot be proposed.
        wrong = self.choice(f.items[0], 'promote', promote={'kind': 'constraint', 'summary': 'Never send unread batches.'})
        refused = self.dispose(f, [wrong]); self.assertFalse(refused['ok'], refused); self.assertEqual(refused['error']['code'], 'VALIDATION_ERROR')
        wrong = self.choice(f.items[0], 'propose', propose={'kind': 'step', 'summary': 'A fact.'})
        refused = self.dispose(f, [wrong]); self.assertFalse(refused['ok'], refused); self.assertEqual(refused['error']['code'], 'VALIDATION_ERROR')
        self.assertEqual(self.records(f), [])
        out = self.dispose(f, [self.propose(f.items[0]), self.propose(f.items[1], 'Invoices are archived by quarter.', kind='decision')])
        self.assertTrue(out['ok'], out)
        for row in self.records(f):
            self.assertEqual((row['status'], row['authority'], row['required_candidate']), ('proposed', 'provisional', 0), row)
            payload = self.content(f, row['record_id'])
            self.assertEqual(payload['provenance']['acceptance'], 'unverified'); self.assertNotIn('approval_attestation', payload['provenance'])
        # Nothing that applies was added: the always-applies set is what it was.
        self.assertEqual(self.query(f, 'SELECT COUNT(*) AS n FROM pm_records WHERE required_candidate=1')[0]['n'], 0)

    def test_the_same_call_again_makes_nothing_twice(self):
        f = self.in_pass(4)
        request = self.base(f, items=[self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'kept_provisional'),
                                      self.choice(f.items[3], 'rejected')])
        self.call(f); first = f.core.execute('consolidation_disposition', request); self.assertTrue(first['ok'], first)
        before = self.sqlstate(f)
        self.call(f); again = f.core.execute('consolidation_disposition', {**request, 'request_id': str(uuid.uuid4())})
        self.assertTrue(again['ok'], again); self.assertTrue(again['replayed'])
        self.assertEqual(again['receipt_id'], first['receipt_id']); self.assertEqual(again['data']['saved'], first['data']['saved'])
        self.assertEqual(before, self.sqlstate(f)); self.assertEqual(self.saves(f), 1); self.assertEqual(len(self.records(f)), 2)
        # The same operation ID with other content is refused and changes nothing.
        other = copy.deepcopy(request); other['request_id'] = str(uuid.uuid4()); other['items'][0]['promote']['summary'] = 'Something else.'
        self.call(f); refused = f.core.execute('consolidation_disposition', other)
        self.assertFalse(refused['ok'], refused); self.assertEqual(refused['error']['code'], 'IDEMPOTENCY_KEY_REUSE')
        self.assertEqual(before, self.sqlstate(f))

    def test_an_interrupted_call_is_finished_by_sending_it_again(self):
        # The process ends at one point after another of the save; the identical call then finishes it.
        points = [('pm65_anchor_written', None), ('pm65_consolidation_control_committed', 'consolidation_plan'),
                  ('m2_action_after_commit', None), ('m2_source_after_commit', None), ('pm65_promotion_ledger_written', None),
                  ('pm65_consolidation_control_committed', 'consolidation_repair'),
                  ('pm65_consolidation_control_committed', 'consolidation_follow_up'), ('pm65_dispositions_written', None)]
        for name, mode in points:
            with self.subTest(point=name, mode=mode):
                f = self.in_pass(3)
                request = self.base(f, items=[self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'kept_provisional')])
                seen = []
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
                self.call(f); out = f.core.execute('consolidation_disposition', {**request, 'request_id': str(uuid.uuid4())})
                self.assertTrue(out['ok'], out)
                self.assertEqual(len(out['data']['saved']['records']), 2); self.assertTrue(out['data']['saved']['read_back_verified'])
                self.assertEqual(self.saves(f), 1); self.assertEqual(len(self.records(f)), 2)
                self.assertEqual(len(self.query(f, 'SELECT 1 FROM pm65_consolidation_batches', plane='continuity')), 1)
                self.assertEqual(len(self.query(f, "SELECT 1 FROM pm65_consolidation_anchors", plane='continuity')), 1)
                self.assertEqual(sorted(n['disposition'] for n in self.notes(f).values()), ['kept_provisional', 'read_back', 'read_back'])
                ended = self.end(f); self.assertTrue(ended['ok'], ended)
                self.assertEqual(self.finish_request(f)['data']['completion_state'], 'completed')

    def test_a_refused_save_gives_the_notes_back_and_does_not_hold_the_request_open(self):
        f = self.in_pass(3)
        module = f.module
        def refuse(event, core, details):
            if event == 'm2_source_before_commit':
                raise module.PMError('STALE_RECORD', 'fixture: the save is refused at its last check')
        f.core.fault_hook = refuse
        try:
            out = self.dispose(f, [self.promote(f.items[0]), self.choice(f.items[1], 'kept_provisional'), self.choice(f.items[2], 'kept_provisional')])
        finally:
            f.core.fault_hook = None
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'STALE_RECORD')
        self.assertIn('Nothing was saved and the notes are back in the queue', out['error']['message'])
        self.assertEqual(out['error']['details']['tidy_up_step'], 'save')
        # Nothing was saved, nothing was decided, the note is undecided again and its batch is closed as not made.
        self.assertEqual(self.records(f), []); self.assertEqual(self.saves(f), 0)
        self.assertEqual({n['disposition'] for n in self.notes(f).values()}, {'undecided'})
        self.assertEqual([b['state'] for b in self.query(f, 'SELECT state FROM pm65_consolidation_batches', plane='continuity')], ['stale'])
        # The same pass can save the note with a new call, and the reserved save that was never made does not keep
        # the request from completing.
        self.read_queue(f); self.assertEqual(len(f.items), 3)        # the anchor's copies are not listed as notes
        out = self.dispose(f, [self.promote(f.items[0]), self.choice(f.items[1], 'kept_provisional'), self.choice(f.items[2], 'kept_provisional')])
        self.assertTrue(out['ok'], out); self.assertEqual(len(self.records(f)), 1)
        self.assertEqual([b['state'] for b in self.query(f, 'SELECT state FROM pm65_consolidation_batches ORDER BY batch_no', plane='continuity')],
                         ['stale', 'committed'])
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        read = self.finish_request(f); self.assertEqual(read['data']['completion_state'], 'completed', read)

    def test_a_save_that_was_never_made_does_not_block_completion_even_without_a_second_try(self):
        f = self.in_pass(2)
        module = f.module
        def refuse(event, core, details):
            if event == 'm2_source_before_commit':
                raise module.PMError('STALE_RECORD', 'fixture: the save is refused at its last check')
        f.core.fault_hook = refuse
        try:
            out = self.dispose(f, [self.promote(f.items[0])])
        finally:
            f.core.fault_hook = None
        self.assertFalse(out['ok'], out)
        self.read_queue(f)
        kept = self.dispose(f, [self.choice(n, 'kept_provisional') for n in f.items]); self.assertTrue(kept['ok'], kept)
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertIn('Nothing became lasting memory', ended['data']['summary'])
        read = self.finish_request(f); self.assertEqual(read['data']['completion_state'], 'completed', read)
        entries = [e for e in read['data'].get('evidence_reconciliation', []) if e.get('reason') == 'tidy_up_save_not_made']
        self.assertTrue(entries or read['data']['completion_state'] == 'completed')

    def test_a_note_outside_the_open_pass_or_without_a_pass_is_refused_before_anything_is_written(self):
        f = self.source_done(3); self.call(f, capture=True); self.prepare_here(f); self.read_queue(f)
        before = self.sqlstate(f)
        out = self.dispose(f, [self.promote(f.items[0])])
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'CONSOLIDATION_PASS_MISSING')
        self.assertIn('memory_consolidation_begin', out['error']['message']); self.assertEqual(before, self.sqlstate(f))
        # A pass that holds two of the three notes: the third cannot be saved through it.
        held = f.items[:2]; self.call(f)
        opened = f.core.execute('consolidation_begin', self.base(f, origins=self.refs(held))); self.assertTrue(opened['ok'], opened)
        before = self.sqlstate(f)
        out = self.dispose(f, [self.promote(f.items[2])])
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'OWNER_MISMATCH'); self.assertEqual(before, self.sqlstate(f))
        out = self.dispose(f, [self.promote(f.items[0], origins=[f.items[2]['origin_key']])])
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'OWNER_MISMATCH'); self.assertEqual(before, self.sqlstate(f))
        # A note already decided in this call's other items, or stale: refused before the save, so nothing is saved.
        stale = self.choice(f.items[1], 'kept_provisional'); stale['expected_revision'] = 7
        out = self.dispose(f, [self.promote(f.items[0]), stale])
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'STALE_DISPOSITION'); self.assertEqual(before, self.sqlstate(f))

    def test_shapes_that_are_refused(self):
        f = self.in_pass(3); before = self.sqlstate(f); note = f.items[0]
        bad = [self.choice(note, 'promote'),                                                        # no "promote"
               self.choice(note, 'promote', promote={'kind': 'step'}),                              # no summary
               self.choice(note, 'promote', promote={'kind': 'step', 'summary': ' '}),
               self.choice(note, 'promote', promote={'kind': 'step', 'summary': 'x' * 501}),
               self.choice(note, 'promote', promote={'kind': 'wording', 'summary': 'A text.'}),
               self.choice(note, 'promote', promote={'kind': 'artifact', 'summary': 'A file.'}),     # no path
               self.choice(note, 'promote', promote={'kind': 'artifact', 'summary': 'A file.', 'path': '/etc/passwd'}),
               self.choice(note, 'promote', promote={'kind': 'artifact', 'summary': 'A file.', 'path': '../outside.txt'}),
               self.choice(note, 'promote', promote={'kind': 'step', 'summary': 'A fact.', 'id': 'REQ-' + str(uuid.uuid4())}),
               self.choice(note, 'promote', promote={'kind': 'step', 'summary': 'A fact.', 'id': 'has space'}),
               self.choice(note, 'promote', promote={'kind': 'step', 'summary': 'A fact.'}, propose={'kind': 'decision', 'summary': 'Both.'}),
               self.choice(note, 'promote', promote={'kind': 'step', 'summary': 'A fact.'}, origins=[note['origin_key']]),
               self.choice(note, 'promote', promote={'kind': 'step', 'summary': 'A fact.'}, origins=['not-a-key']),
               self.choice(note, 'kept_provisional', promote={'kind': 'step', 'summary': 'A fact.'}),
               self.choice(note, 'kept_provisional', origins=[f.items[1]['origin_key']]),
               self.choice(note, 'promoted'), self.choice(note, 'read_back'), self.choice(note, 'accept')]
        for item in bad:
            out = self.dispose(f, [item])
            self.assertFalse(out['ok'], item); self.assertEqual(out['error']['code'], 'VALIDATION_ERROR', (item, out['error']))
        self.assertEqual(before, self.sqlstate(f))
        # An id that is taken, and the same note in two records, are refused before anything is written.
        self.assertTrue(self.dispose(f, [self.promote(f.items[0], id='STEP-TAKEN')])['ok'])
        before = self.sqlstate(f)
        out = self.dispose(f, [self.promote(f.items[1], id='STEP-TAKEN')])
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'VALIDATION_ERROR'); self.assertIn('exists already', out['error']['message'])
        out = self.dispose(f, [self.promote(f.items[1], origins=[f.items[2]['origin_key']]), self.promote(f.items[2], 'Another fact.')])
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'VALIDATION_ERROR')
        self.assertEqual(before, self.sqlstate(f))

    def test_review_takes_twenty_proposals_by_default_and_the_rest_wait(self):
        f = self.in_pass(5); self.setting(f, 'review_proposals_max: 2')
        out = self.dispose(f, [self.propose(f.items[i], 'Rule number ' + str(i) + ' for the weekly batch.') for i in range(4)] +
                              [self.promote(f.items[4])])
        self.assertTrue(out['ok'], out); data = out['data']
        self.assertEqual((data['saved']['notes_proposed'], data['saved']['notes_promoted']), (2, 1))
        self.assertEqual(data['waiting']['notes'], 2); self.assertEqual(data['waiting']['proposals_max'], 2)
        self.assertIn('2 proposal(s) were not saved', data['waiting']['message']); self.assertIn('kept_provisional', data['waiting']['message'])
        waiting = [x for x in data['items'] if x.get('waiting') == 'review_full']
        self.assertEqual({x['origin_key'] for x in waiting}, {f.items[2]['origin_key'], f.items[3]['origin_key']})
        notes = self.notes(f)
        self.assertEqual([notes[f.items[i]['origin_key']]['disposition'] for i in range(5)],
                         ['read_back', 'read_back', 'undecided', 'undecided', 'read_back'])
        self.assertEqual(len([r for r in self.records(f) if r['status'] == 'proposed']), 2)
        # While Review is full a propose saves nothing; a fact can still be promoted.
        self.read_queue(f); left = [n for n in f.items if n['disposition'] == 'undecided']
        before = self.records(f)
        out = self.dispose(f, [self.propose(left[0], 'One more rule.')])
        self.assertTrue(out['ok'], out); self.assertNotIn('saved', out['data']); self.assertEqual(out['data']['waiting']['notes'], 1)
        self.assertFalse(out['data']['durable_promotion']); self.assertEqual(before, self.records(f))
        # Kept as notes for now, the pass can end; a later pass proposes them once the person has reviewed.
        kept = self.dispose(f, [self.choice(n, 'kept_provisional') for n in left]); self.assertTrue(kept['ok'], kept)
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertEqual(ended['data']['counts'], {'promoted': 1, 'proposed': 2, 'kept': 2, 'dropped': 0, 'left': 0, 'records': 3})
        from memory_v801_tidy_up import PROPOSALS_MAX
        self.assertEqual(PROPOSALS_MAX[0], 20)

    def test_a_pass_that_saves_nothing_still_ends_and_says_so_in_words(self):
        f = self.in_pass(2)
        kept = self.dispose(f, [self.choice(n, 'kept_provisional') for n in f.items]); self.assertTrue(kept['ok'], kept)
        self.assertFalse(kept['data']['durable_promotion']); self.assertNotIn('saved', kept['data'])
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertEqual(ended['data']['counts'], {'promoted': 0, 'proposed': 0, 'kept': 2, 'dropped': 0, 'left': 0, 'records': 0})
        self.assertIn('Nothing became lasting memory', ended['data']['summary'])

    def test_the_passes_own_output_is_only_for_the_planned_batch_of_an_open_pass(self):
        f = self.in_pass(2)
        # An action that names it without a planned batch cannot be reserved; a declared output still can.
        body = f.h.current(f)['request']
        action = {'action_id': 'ACT-' + str(uuid.uuid4()), 'action_type': 'source_operation', 'output_refs': [TIDY_OUTPUT],
                  'condition_refs': [], 'original_operation_id': str(uuid.uuid4()), 'external_key': None, 'may_external_effect': False,
                  'expected': {'workflow_id': body['workflow_id'], 'date_scope': body['date_scope'], 'scope': body['scope'],
                               'outputs': {TIDY_OUTPUT: {}}}}
        before = self.sqlstate(f); self.call(f)
        refused = f.core.execute('request_plan_action', self.base(f, action=action))
        self.assertFalse(refused['ok'], refused); self.assertEqual(refused['error']['code'], 'COMPLETION_EVIDENCE_INCOMPLETE')
        self.assertIn('tidy-up passes', refused['error']['message']); self.assertEqual(before, self.sqlstate(f))
        # The long route may use it too, but only to create the five kinds, a decision or rule only as proposed.
        anchor = self.anchor(f, f.items)
        def plan(items):
            targets = [{'kind': x['kind'], 'id': x['id']} for x in items]
            self.call(f)
            return f.core.execute('consolidation_plan', self.base(
                f, pass_id=f.pass_id, anchor_id=anchor['data']['checkpoint_id'], payload_sha256=anchor['data']['payload_sha256'],
                items=items, output_records={TIDY_OUTPUT: targets},
                origin_records={note['origin_key']: [target] for note, target in zip(f.items, targets)}))
        for item in ({'action': 'create', 'kind': 'decision', 'id': 'DEC-X', 'expected_version': 0, 'status': 'accepted',
                      'content': {'summary': 'Accepted by nobody.', 'body': 'Accepted by nobody.'}},
                     {'action': 'create', 'kind': 'wording', 'id': 'WORD-X', 'expected_version': 0, 'content': {'title': 'T', 'body': 'B'}},
                     {'action': 'update', 'kind': 'task', 'id': 'WEEK-SOURCE', 'expected_version': 1, 'content': {'summary': 'Changed.'}}):
            before = self.sqlstate(f); refused = plan([item])
            self.assertFalse(refused['ok'], refused); self.assertEqual(refused['error']['code'], 'VALIDATION_ERROR'); self.assertEqual(before, self.sqlstate(f))
        ok = plan([{'action': 'create', 'kind': 'step', 'id': 'STEP-LONG-ROUTE', 'expected_version': 0, 'content': {'summary': 'A fact.'}}])
        self.assertTrue(ok['ok'], ok); self.assertEqual(ok['data']['batch']['action_template']['output_refs'], [TIDY_OUTPUT])
        # Any other undeclared output is refused as before.
        self.assertEqual(self.query(f, 'SELECT COUNT(*) AS n FROM pm65_consolidation_batches', plane='continuity')[0]['n'], 1)

    def test_a_note_that_is_saved_cannot_be_decided_again(self):
        f = self.in_pass(2)
        self.assertTrue(self.dispose(f, [self.promote(f.items[0])])['ok'])
        before = self.sqlstate(f)
        for item in (self.choice(f.items[0], 'rejected'), self.promote(f.items[0], 'Once more.')):
            out = self.dispose(f, [item]); self.assertFalse(out['ok'], out)
            self.assertIn(out['error']['code'], {'CONSOLIDATION_ITEM_LOCKED', 'STALE_DISPOSITION'}); self.assertEqual(before, self.sqlstate(f))
        self.read_queue(f)
        saved = next(n for n in f.items if n['origin_key'] in {x['origin_key'] for x in f.items} and n['disposition'] == 'read_back')
        self.assertEqual(saved['record_refs'][0]['kind'], 'step'); self.assertTrue(saved['read_back'])

    def test_with_search_vectors_on_the_records_get_their_vectors_and_are_read_back(self):
        f = self.in_pass(3, provider=True)
        out = self.dispose(f, [self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'kept_provisional')])
        self.assertTrue(out['ok'], out); self.assertTrue(out['data']['saved']['read_back_verified'])
        jobs = self.query(f, "SELECT state FROM pm_jobs WHERE kind='embedding' AND receipt_id=(SELECT receipt_id FROM pm_commits "
                             "WHERE operation_type='promote_task_checkpoint')")
        self.assertEqual([j['state'] for j in jobs], ['succeeded', 'succeeded'])
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertEqual(self.finish_request(f)['data']['completion_state'], 'completed')

    def test_a_read_back_that_had_to_wait_is_tried_again_when_the_pass_ends(self):
        f = self.in_pass(2, provider=True); working = f.core.provider
        def slow(texts, identity, timeout):
            raise TimeoutError('fixture: the search model is still loading')
        f.core.provider = slow
        out = self.dispose(f, [self.promote(f.items[0]), self.choice(f.items[1], 'kept_provisional')])
        self.assertTrue(out['ok'], out); saved = out['data']['saved']
        self.assertEqual(len(saved['records']), 1); self.assertFalse(saved['read_back_verified'])
        self.assertIn('memory_consolidation_end tries it again', saved['read_back_note'])
        self.assertEqual(self.notes(f)[f.items[0]['origin_key']]['disposition'], 'promoted')
        # While the model is still away the pass cannot end as done (the record is saved, its read-back is not).
        refused = self.end(f); self.assertFalse(refused['ok'], refused); self.assertEqual(refused['error']['code'], 'CONSOLIDATION_FOLLOW_UP_PENDING')
        f.core.provider = working
        # (Fixture: the job's wait before its next try is over. The pass's end then tries the read-back itself.)
        self.corrupt(f.core.db, "UPDATE pm_jobs SET available_at_ms=0 WHERE kind='embedding' AND state='retry_wait'")
        self.call(f)
        ended = f.core.execute('consolidation_end', self.base(f, pass_id=f.pass_id, disposition='done', reason='Every note has a decision.'))
        self.assertTrue(ended['ok'], ended); self.assertEqual(ended['data']['counts']['promoted'], 1)
        self.assertEqual(self.notes(f)[f.items[0]['origin_key']]['disposition'], 'read_back')


class TheWrittenSteps(TidyUpHelpers):
    """The steps as the references write them, call for call, with the call they give to copy. On 8.0.0 the same
    walk ended with nothing saved (the proof is kept with the build tools); here it ends with records made."""

    def reference(self, name):
        from test_v620_m1 import SCRIPTS
        return (SCRIPTS.parent / 'references' / name).read_text(encoding='utf-8')

    def api_name(self):
        """The API reference of the release under test. Its file name carries the release's version, so a later
        release's file is found by the version the engine itself states (8.0.2 renamed it and two tests here still
        asked for API-8.0.1.md)."""
        import re
        from test_v620_m1 import SCRIPTS
        version = re.search(r"^VERSION = '([0-9.]+)'", (SCRIPTS / 'memory_v62.py').read_text(encoding='utf-8'), re.M).group(1)
        return 'API-' + version + '.md'

    def steps(self, text):
        start = text.index('## Tidy-up pass, step by step')
        return text[start:text.index('\n## ', start + 5)]

    def copy_ready(self, text):
        block = self.steps(text).split('```json', 1)[1].split('```', 1)[0]
        return json.loads(block)

    def read(self, f, operation, **fields):
        request = {k: v for k, v in self.base(f).items() if k not in {'operation_id', 'active_request_ref', 'task_fence'}}
        request.update(fields); self.call(f)
        out = f.core.execute(operation, request); self.assertTrue(out['ok'], out)
        return out

    def test_a_pass_that_follows_the_written_steps_ends_with_records_made(self):
        f = self.source_done(5); self.call(f, capture=True)
        row = self.read(f, 'task_lease_status', task_id='TASK-A')['data']
        lease = {k: v for k, v in self.base(f).items() if k not in {'active_request_ref', 'task_fence'}}
        self.call(f); released = f.core.execute('task_lease', {**lease, 'task_id': 'TASK-A', 'action': 'release', 'expected_fence': row['fence'],
                                                               'expected_owner_task_run_id': row['owner_task_run_id']})
        self.assertTrue(released['ok'], released)
        before = len(self.records(f))
        # 1. status, then the queue.
        self.read(f, 'consolidation_status'); notes, cursor = [], None
        for _ in range(20):
            page = self.read(f, 'consolidation_queue', active_request_ref=f.h.current(f)['ref'], **({'cursor': cursor} if cursor else {}))
            notes.extend(page['data']['items']); cursor = page['data']['next_cursor']
            if cursor is None:
                break
        self.assertEqual(len(notes), 5)
        self.assertTrue(all({'checkpoint_id', 'payload_sha256', 'origin_key', 'decision_revision', 'field', 'value'} <= set(n) for n in notes))
        # 2 and 3. the lease and a fresh preparation.
        row = self.read(f, 'task_lease_status', task_id='TASK-A')['data']
        lease = {k: v for k, v in self.base(f).items() if k not in {'active_request_ref', 'task_fence'}}
        self.call(f); claimed = f.core.execute('task_lease', {**lease, 'task_id': 'TASK-A', 'action': 'claim', 'expected_fence': row['fence'],
                                                              'expected_owner_task_run_id': row['owner_task_run_id'], 'lease_seconds': 900})
        self.assertTrue(claimed['ok'], claimed); f.fence = claimed['data']['fence']; self.prepare_here(f)
        # 4. begin.
        self.call(f); opened = f.core.execute('consolidation_begin', self.base(f, origins=self.refs(notes))); self.assertTrue(opened['ok'], opened)
        f.pass_id = opened['data']['pass_id']
        # 5. the disposition call exactly as the reference gives it to copy, its placeholders filled from the queue.
        for name in ('AGENTS-DETAILS.md', self.api_name()):
            self.assertEqual(self.copy_ready(self.reference(name)), self.copy_ready(self.reference('AGENTS-DETAILS.md')), name)
        body = self.copy_ready(self.reference('AGENTS-DETAILS.md'))
        self.assertEqual([x['disposition'] for x in body['items']], ['promote', 'propose', 'kept_provisional'])
        body['active_request_ref'] = f.h.current(f)['ref']; body['task_fence'] = f.fence
        for item, note in zip(body['items'], notes):
            item.update({k: note[k] for k in ('checkpoint_id', 'payload_sha256', 'origin_key')}, expected_revision=note['decision_revision'])
        body['items'][0]['promote']['summary'] = 'The weekly batch is built on Mondays.'
        body['items'][1]['propose']['summary'] = 'Never send a batch before the person has read it.'
        self.call(f); out = f.core.execute('consolidation_disposition', {**self.base(f), **body}); self.assertTrue(out['ok'], out)
        self.assertEqual([(r['kind'], r['status']) for r in out['data']['saved']['records']], [('constraint', 'proposed'), ('step', 'recorded')])
        # The reply returns the reference the save advanced to; the rest of the pass uses it.
        self.assertEqual(out['data']['active_request_ref'], f.h.current(f)['ref'])
        rest = self.dispose(f, [self.choice(n, 'superseded') for n in notes[3:]]); self.assertTrue(rest['ok'], rest)
        # 6. end as done: the reply counts the pass.
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertEqual(ended['data']['counts'], {'promoted': 1, 'proposed': 1, 'kept': 1, 'dropped': 2, 'left': 0, 'records': 2})
        read = self.finish_request(f); self.assertEqual(read['data']['completion_state'], 'completed', read)
        self.assertEqual(len(self.records(f)), before + 2)

    def test_every_place_that_tells_a_chat_how_to_tidy_up_names_the_call_that_saves(self):
        from test_v620_m1 import SCRIPTS
        root = SCRIPTS.parents[2]
        block = next(path for path in (root / 'AGENTS-SNIPPET-mac-linux.md', root / 'AGENTS-SNIPPET-windows.md') if path.exists()).read_text(encoding='utf-8')
        start = block.index('## Consolidation'); rule = ' '.join(block[start:block.index('\n## ', start + 5)].split())
        for words in ('save what lasts, propose what should be a rule, drop the rest', '"disposition": "promote"',
                      '"promote": {"kind": "step", "summary": "<text>"}', 'never accept one yourself', '`user_constraints`',
                      'At most 20 wait per project'):
            self.assertIn(words, rule)
        for name in ('AGENTS-DETAILS.md', self.api_name()):
            steps = self.steps(self.reference(name)); plain = ' '.join(steps.split())
            for words in ('save what lasts, propose what should be a rule, drop the rest', '`user_constraints` note that reads like a standing instruction',
                          'An AI never accepts', '"origins"', '`data.active_request_ref`', '`data.counts`', '`review_proposals_max`',
                          'same `operation_id`', '### Consolidation: the long route', '`memory-tidy-up`'):
                self.assertIn(words, plain, (name, words))
            self.assertNotIn('API reference, "Consolidation"', plain)      # the pointer to a part that did not exist
        api = self.reference(self.api_name())
        self.assertIn('## What changed in 8.0.1\n', api)
        self.assertLess(api.index('## What changed in 8.0.1\n'), api.index('## What changed in 8.0.0\n'))
        for text in (block, self.reference('AGENTS-DETAILS.md'), api):
            self.assertNotIn('\u2014', text)

    def test_the_tool_list_a_chat_sees_says_that_a_pass_saves(self):
        # Until 8.0.0 the tool's own description said it "does not promote permanent memory".
        from test_v620_m1 import SCRIPTS
        root = SCRIPTS.parents[2]
        for plugin in ('codex-plugin-folder', 'claude-plugin-folder'):
            server = (root / plugin / 'project-memory/mcp-server/project_memory_server.py').read_text(encoding='utf-8')
            self.assertNotIn('does not promote permanent memory', server, plugin)
            start = server.index("name='memory_consolidation_disposition'")
            described = server[start:server.index('async def memory_consolidation_disposition', start)]
            for words in ('promote (save it as a lasting step, task or artifact)', 'propose (save a decision or rule as proposed',
                          'nothing here accepts one', 'returns the new active_request_ref', 'same operation ID'):
                self.assertIn(words, described, (plugin, words))
            start = server.index("name='memory_consolidation_queue'")
            self.assertIn('with source "history"', server[start:server.index('async def memory_consolidation_queue', start)])
            start = server.index("name='memory_consolidation_end'")
            self.assertIn('promoted, proposed, kept, dropped, left', server[start:server.index('async def memory_consolidation_end', start)])

    def test_the_hooks_offer_says_what_to_do_in_plain_words(self):
        import inspect
        import memory_v65_consolidation_schedule as schedule
        source = inspect.getsource(schedule)
        self.assertNotIn('anchor and batch controls', source)
        text = ' '.join(source.split())
        for words in ('Save what lasts, propose what should be a rule, drop the rest', '"disposition": "promote"',
                      'never accept it yourself', 'same operation_id'):
            self.assertIn(words, text.replace("' '", '').replace("'  '", ''))
        self.assertEqual(set(schedule.WHY), {'request_work_finished', 'three_verified_checkpoints', 'configured_checkpoint_threshold',
                                             'post_recovery_anchor'})


class TheRecallMeasure(TidyUpHelpers):
    """What the recall check of every release runs: on a disposable store a scripted pass promotes facts and proposes
    rules, and a search then has to find every promoted fact as saved memory. A release whose passes stop saving, or
    whose saved facts cannot be found, fails here. With PM_TIDY_UP_MEASURE set, the counts are written to that file."""
    FACTS = [('The quarterly supplier invoices are archived in the ledger folder.', 'supplier invoices archived ledger'),
             ('The staging server is rebuilt from the golden image every Sunday night.', 'staging server golden image Sunday'),
             ('Customer exports use semicolons because the accounting import needs them.', 'customer exports semicolons accounting'),
             ('The newsletter template lives in the marketing drive under campaigns.', 'newsletter template marketing drive'),
             ('Refunds above the limit need a second approval from the finance lead.', 'refunds second approval finance lead')]
    RULES = ['Never send a batch before the person has read it.', 'Invoices are always archived by quarter.']

    def test_a_scripted_pass_promotes_and_proposes_and_every_saved_fact_is_found_again(self):
        import os
        f = self.in_pass(8)
        items = [self.promote(note, fact) for note, (fact, _) in zip(f.items, self.FACTS)]
        items += [self.propose(f.items[5], self.RULES[0]), self.propose(f.items[6], self.RULES[1], kind='decision'),
                  self.choice(f.items[7], 'superseded')]
        out = self.dispose(f, items); self.assertTrue(out['ok'], out)
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        made = {r['id']: r for r in out['data']['saved']['records']}
        by_note = {x['origin_key']: x['record']['id'] for x in out['data']['items'] if x.get('record')}
        tree = self.query(f, "SELECT * FROM pm_worktrees WHERE worktree_id='WT-main'")[0]
        found = 0
        for note, (_, question) in zip(f.items, self.FACTS):
            self.call(f)
            reply = f.core.execute('search_memory', {'api_version': 2, 'request_id': str(uuid.uuid4()), **f.identity2,
                                                    'worktree_id': 'WT-main', 'expected_worktree_sha256': f.core._worktree_fingerprint(tree),
                                                    'query': question, 'max_records': 8})
            self.assertTrue(reply['ok'], reply)
            found += int(by_note[note['origin_key']] in [x['id'] for x in reply['data']['relevant']])
        rows = self.records(f)
        numbers = {'notes': len(f.items), 'promoted': ended['data']['counts']['promoted'], 'proposed': ended['data']['counts']['proposed'],
                   'records': len(made), 'facts_found_again': found, 'facts': len(self.FACTS),
                   'accepted_without_the_person': sum(1 for r in rows if r['kind'] in ('decision', 'constraint') and r['status'] != 'proposed'),
                   'read_back_verified': bool(out['data']['saved']['read_back_verified'])}
        target = os.environ.get('PM_TIDY_UP_MEASURE')
        if target:
            with open(target, 'w', encoding='utf-8') as stream:
                json.dump(numbers, stream, sort_keys=True)
        self.assertEqual(numbers, {'notes': 8, 'promoted': 5, 'proposed': 2, 'records': 7, 'facts_found_again': 5, 'facts': 5,
                                   'accepted_without_the_person': 0, 'read_back_verified': True})


class AnImportantMessage(M1Fixture):
    """A message the person marked important gets its own checkpoint at once (6.6.8). From 8.0.1 the request also
    asks the chat to propose it as a decision or rule when it is one, in the same turn."""
    for _name, _fn in vars(priority_cases.PriorityIntegrationTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def request_after(self, text):
        f, b, helper = self.setup()
        self.saved_and_verified(f, b, helper.due(f, b))
        self.prompt(f, b, text); self.capture(f)
        _, data = b.observe(f, tool='mcp__project_memory__memory_request_capture')
        self.assertTrue(data['checkpoint_due'], data); self.assertEqual(data['trigger_reason'], 'priority_cue')
        return ' '.join(data['message'].split()), f

    def test_a_decision_or_standing_instruction_marked_important_is_also_proposed(self):
        for text, cue in ((priority_cases.PROMPT, 'explicit'), ('We decided to go with the yearly archive.', 'decision'),
                          ('Change of plan: from now on keep the backups for 30 days.', 'steer')):
            with self.subTest(cue=cue):
                message, f = self.request_after(text)
                self.assertIn('marked important (' + cue + ')', message)
                # 8.1.0: in the same call (memory_v810_remember); until 8.0.5 it named a tidy-up pass of six calls.
                for words in ('If it is a decision or an instruction for every later chat', '"remember": [{"kind": "constraint" or "decision"',
                              'to this same call', 'saved as proposed', 'waits for the person in Review'):
                    self.assertIn(words, message)
                self.assertLessEqual(len(message.encode()), 2000)
                self.assertNotIn('yearly archive', message); self.assertNotIn('30 days', message)      # never the person's words

    def test_a_milestone_is_saved_and_nothing_is_proposed(self):
        message, f = self.request_after('Milestone reached: the importer is done.')
        self.assertIn('marked important (milestone)', message)
        self.assertNotIn('propose', message)


class TidyUpUnderAStandingGrant(TidyUpHelpers):
    """The same pass in a chat that saves under the project's standing grant (Claude Code)."""
    HELPER = claude_cases.ClaudeGrantHelpers
    GRANT = True

    def test_a_chat_under_the_standing_grant_promotes_and_proposes(self):
        f = self.in_pass(4)
        out = self.dispose(f, [self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'kept_provisional'),
                               self.choice(f.items[3], 'rejected')])
        self.assertTrue(out['ok'], out); self.assertTrue(out['data']['saved']['read_back_verified'])
        manifest = json.loads(self.query(f, "SELECT validation_manifest_json FROM pm_commits WHERE operation_type='promote_task_checkpoint'")[0]['validation_manifest_json'])
        self.assertEqual(manifest['input_basis']['coverage'], 'claude_code_standing_grant')       # the save says under what it was made
        self.assertEqual(manifest['output_records'], {TIDY_OUTPUT: [{'kind': r['kind'], 'id': r['id']} for r in
                                                                    sorted(out['data']['saved']['records'], key=lambda r: (r['kind'] != 'step', r['id']))]})
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertEqual(self.finish_request(f)['data']['completion_state'], 'completed')

    def test_with_the_grant_switched_off_nothing_is_saved_and_the_notes_stay_in_the_queue(self):
        f = self.in_pass(2); f.grant_off = True
        out = self.dispose(f, [self.promote(f.items[0])])
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertEqual(out['error']['details']['tidy_up_step'], 'prepare')
        self.assertEqual(self.records(f), []); self.assertEqual({n['disposition'] for n in self.notes(f).values()}, {'undecided'})


if __name__ == '__main__':
    import unittest
    unittest.main()
