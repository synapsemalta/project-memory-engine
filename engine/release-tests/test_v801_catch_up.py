# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.1: the notes that piled up, grouped, so chats can work through them (memory_v801_catch_up).

A tidy-up pass sorts the notes of its own chat only. Notes of chats that ended without saving them are served to any
chat of the project as groups (the same thing said several times is one group, most-said first, what the person said
as constraints before evidence and open questions). A chat restates a group's text in its own checkpoint and saves it
through a normal pass; the group then leaves the list. Disposable fixture stores and a stand-in search model only.
"""
import hashlib
import json
import sys
import time
import uuid

from test_v620_m1 import SCRIPTS
from test_v667_fixes import authorized
import test_v720_checkpoint_search as history_cases
import test_v801_tidy_up as tidy_cases
import test_v668_background as bg

sys.path.insert(0, str(SCRIPTS))
import memory_v801_catch_up as catch_up  # noqa: E402
import memory_v801_tidy_up as tidy  # noqa: E402
import memory_v65_background as background  # noqa: E402

RULE = 'Always park the car at the harbour'
RULE_AGAIN = 'Always park the automobile at the quay'            # the stand-in model reads these two as the same
OTHER_RULE = 'Never send an invoice without the purchase number'
FACT = 'The ledger export lives in the finance folder'
QUESTION = 'Who approves the quarterly budget'


def old_checkpoints(f, payloads, *, chat='codex:an-earlier-chat', start_ms=None, step_ms=60000):
    """Test-only: checkpoints of another, earlier chat of the same project, written straight into the store."""
    now = int(time.time() * 1000)
    start = now - (len(payloads) + 5) * step_ms if start_ms is None else start_ms
    run = str(uuid.uuid4())
    with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
        for i, extra in enumerate(payloads):
            payload = {'payload_version': 3, 'project_id': f.identity['project_id'], 'task_run_id': run,
                       'scope': {'task_id': 'TASK-EARLIER'}, 'objective': 'Earlier work in the fixture project',
                       'current_subtask': 'Earlier step %d' % i, 'exact_next_action': 'Carry on', 'last_completed': 'Earlier step %d done' % i,
                       'user_constraints': [], 'evidence': [], 'provisional_hypotheses': [], 'open_questions': [],
                       'working_files': [], 'active_task_ids': [], 'relevant_decision_ids': []}
            payload.update(extra)
            text = history_cases.canonical(payload)
            checkpoint = 'CP-' + str(uuid.uuid4()); ts = history_cases.stamp(start + i * step_ms)
            conn.execute('INSERT INTO checkpoints(checkpoint_id,host_session_key,agent_id,parent_checkpoint_id,generation,trigger,'
                         'status,payload_json,payload_sha256,last_durable_step_id,created_ts,updated_ts,idempotency_key) '
                         'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (checkpoint, chat, 'root', None, 1, 'semantic_change', 'provisional', text,
                          hashlib.sha256(text.encode()).hexdigest(), None, ts, ts, 'test-' + checkpoint))
        conn.commit()


PILE = [{'user_constraints': [RULE]}, {'user_constraints': [RULE], 'evidence': [FACT]}, {'user_constraints': [RULE, OTHER_RULE]},
        {'user_constraints': [RULE_AGAIN], 'evidence': [FACT], 'open_questions': [QUESTION]}]


class TheList(history_cases.Base):
    def chores(self, f, provider=None):
        return self.drain(f, provider=provider)[1]

    def test_notes_that_say_the_same_are_one_group_and_the_most_said_comes_first(self):
        f = self.store(meaning=True); old_checkpoints(f, PILE)
        status = self.chores(f, provider=history_cases.stand_in)
        if status['earlier_notes'].get('waiting_for_vectors'):
            status = self.chores(f, provider=history_cases.stand_in)
        self.assertEqual(status['earlier_notes']['state'], 'ready', status)
        found = catch_up.feed(f.memory)
        self.assertTrue(found['ready'])
        self.assertEqual([(x['field'], x['said']) for x in found['items']],
                         [('user_constraints', 4), ('user_constraints', 1), ('evidence', 2), ('open_questions', 1)])
        first = found['items'][0]
        self.assertEqual(first['text'], RULE); self.assertEqual(first['also_said_as'], [RULE_AGAIN]); self.assertEqual(first['texts'], 2)
        self.assertEqual(first['kind'], 'your constraint')
        self.assertEqual(found['notes_waiting'], 4)
        self.assertEqual(found['waiting_by_field'], {'user_constraints': 2, 'evidence': 1, 'open_questions': 1})
        self.assertEqual(catch_up.numbers(f.memory)['notes_waiting'], 4)
        # The chores' own report carries the number (the control panel and the watcher read it there).
        self.assertEqual(status['earlier_notes']['notes_waiting'], 4)
        # Routine fields never enter the list.
        texts = json.dumps(found)
        for routine in ('Earlier step', 'Carry on', 'Earlier work in the fixture project'):
            self.assertNotIn(routine, texts)

    def test_without_a_search_model_each_distinct_text_is_its_own_group(self):
        f = self.store(); old_checkpoints(f, PILE)
        status = self.chores(f)
        self.assertEqual(status['earlier_notes']['state'], 'ready', status)
        found = catch_up.feed(f.memory)
        self.assertEqual([(x['field'], x['said'], x['text']) for x in found['items']],
                         [('user_constraints', 3, RULE)] + sorted([('user_constraints', 1, RULE_AGAIN), ('user_constraints', 1, OTHER_RULE)],
                                                                   key=lambda x: [i['text'] for i in found['items']].index(x[2])) +
                         [('evidence', 2, FACT), ('open_questions', 1, QUESTION)])
        self.assertEqual(found['notes_waiting'], 5)

    def test_a_note_that_a_chat_saved_or_dropped_leaves_the_list_and_a_kept_one_stays(self):
        f = self.store(meaning=True); old_checkpoints(f, PILE)
        self.chores(f, provider=history_cases.stand_in); self.chores(f, provider=history_cases.stand_in)
        self.assertEqual(catch_up.numbers(f.memory)['notes_waiting'], 4)
        from memory_v65_schema import ensure
        now = int(time.time() * 1000)
        def ledger(text, disposition, refs=None):
            # Test-only: the state a note with this text reached in some chat's own tidy-up.
            key = hashlib.sha256(('note:' + text + disposition).encode()).hexdigest()
            with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
                conn.execute('BEGIN IMMEDIATE'); ensure(conn)
                conn.execute('INSERT INTO pm65_consolidation_items(origin_key,checkpoint_id,field,entry_sha256,entry_json,occurrences,'
                             'category,disposition,decision_revision,record_refs_json,created_ms,updated_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                             (key, 'CP-' + str(uuid.uuid4()), 'user_constraints', key, json.dumps(text), 1, 'candidate', disposition, 1,
                              json.dumps(refs) if refs else None, now, now))
                conn.commit()
        ledger(OTHER_RULE, 'kept_provisional')                      # kept as a note: still waits
        self.chores(f, provider=history_cases.stand_in)
        self.assertEqual(catch_up.numbers(f.memory)['notes_waiting'], 4)
        # A chat restated the second wording and proposed it: the whole group is dealt with.
        ledger('  always park the AUTOMOBILE at the quay ', 'read_back', [{'kind': 'constraint', 'id': 'CON-PARKING', 'version': 1}])
        ledger(FACT, 'rejected')
        status = self.chores(f, provider=history_cases.stand_in)
        found = catch_up.feed(f.memory)
        self.assertEqual([x['text'] for x in found['items']], [OTHER_RULE, QUESTION])
        self.assertEqual(found['notes_waiting'], 2); self.assertEqual(status['earlier_notes']['dealt_with'], 2)

    def test_it_is_private_derived_and_started_again_when_it_is_another_projects(self):
        f = self.store(); old_checkpoints(f, PILE); self.chores(f)
        file = f.memory / 'runtime' / catch_up.NAME
        self.assertTrue(file.is_file())
        if sys.platform != 'win32':
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        with authorized(file) as conn:
            conn.execute("UPDATE meta SET value='another-project' WHERE key='project_id'"); conn.commit()
        self.chores(f)
        self.assertEqual(catch_up.numbers(f.memory)['notes_waiting'], 5)        # rebuilt from the index and the ledger
        # Without the file, or without the checkpoint index, it says it is not ready and serves nothing.
        g = self.store()
        self.assertEqual(catch_up.numbers(g.memory), {'ready': False})
        self.assertEqual(catch_up.feed(g.memory)['items'], [])

    def test_the_numbers_of_a_week_and_the_watchers_question(self):
        week = {'days': 7, 'passes_in_days': 3, 'notes_decided_in_days': 30, 'learned': {'records': 0, 'promoted': 0, 'proposed': 0}}
        self.assertTrue(tidy.nothing_learned(week))
        for change in ({'passes_in_days': 0}, {'notes_decided_in_days': 29}, {'learned': {'records': 1, 'promoted': 1, 'proposed': 0}}):
            self.assertFalse(tidy.nothing_learned({**week, **change}), change)
        self.assertFalse(tidy.nothing_learned(None))


class TheCatchUpRound(tidy_cases.TidyUpHelpers):
    """One round as a chat makes it: read the waiting groups, restate one in its own checkpoint, save it in a pass."""

    def chores(self, f):
        with bg.chores_on():
            background.drain(f.memory, seconds=8.0, reason='test', provider=getattr(f.core, 'provider', None))
        return json.loads((f.memory / 'runtime/background/status.json').read_text())

    def history(self, f, **more):
        request = {k: v for k, v in self.base(f).items() if k not in {'operation_id', 'task_fence'}}
        self.call(f)
        out = f.core.execute('consolidation_queue', {**request, 'source': 'history', **more}); self.assertTrue(out['ok'], out)
        return out['data']

    def test_an_earlier_fact_saved_with_a_checkpoint_leaves_the_list_too(self):
        # 8.1.0: "remember" (memory_v810_remember) saves without a pass, so no note of this chat says it was dealt with
        f = self.source_done(1); old_checkpoints(f, PILE); self.chores(f)
        self.call(f, capture=True); self.prepare_here(f)
        self.assertIn(FACT, [x['text'] for x in self.history(f)['items']])
        import test_v620_m2_full_recovery as recovery_cases
        cp = recovery_cases.FullRecoveryTests.checkpoint_request(f.h, f)
        cp.update(task_fence=f.fence, remember=[{'kind': 'step', 'summary': FACT}])
        self.call(f); saved = f.core.execute('checkpoint_task', cp); self.assertTrue(saved['ok'], saved)
        self.assertEqual(len(saved['data']['remembered']['records']), 1, saved['data']['remembered'])
        at_once = self.history(f)
        self.assertNotIn(FACT, [x['text'] for x in at_once['items']]); self.assertIn(RULE, [x['text'] for x in at_once['items']])
        self.assertEqual(at_once['notes_waiting'], 4)
        self.chores(f)
        after = self.history(f)
        self.assertNotIn(FACT, [x['text'] for x in after['items']]); self.assertEqual(after['notes_waiting'], 4)

    def test_a_chat_reads_the_waiting_groups_restates_one_and_saves_it_and_the_group_leaves_the_list(self):
        f = self.source_done(1); old_checkpoints(f, PILE)
        status = self.chores(f)
        self.assertEqual(status['earlier_notes']['notes_waiting'], 5, status)        # (no search model in this fixture)
        self.call(f, capture=True); self.prepare_here(f)
        listed = self.history(f)
        self.assertEqual(listed['source'], 'history'); self.assertEqual(listed['authority'], 'history'); self.assertTrue(listed['read_only'])
        self.assertEqual(listed['items'][0]['text'], RULE); self.assertEqual(listed['items'][0]['said'], 3)
        self.assertEqual(listed['notes_waiting'], 5); self.assertEqual(listed['review'], {'proposals_waiting': 0, 'proposals_max': 20, 'room': 20})
        self.assertIn('word for word', listed['about'])
        self.assertEqual(len(self.history(f, limit=2)['items']), 2)
        # The chat's own queue is unchanged by it: an earlier chat's notes are never sorted in place.
        own = self.read_queue(f); self.assertEqual(len(own), 1)
        # Restated word for word in the chat's own checkpoint, then a normal pass on that checkpoint.
        import test_v620_m2_full_recovery as recovery_cases
        cp = recovery_cases.FullRecoveryTests.checkpoint_request(f.h, f); cp.update(task_fence=f.fence)
        cp['payload']['user_constraints'] = [RULE]; cp['payload']['evidence'] = [FACT]
        self.call(f); saved = f.core.execute('checkpoint_task', cp); self.assertTrue(saved['ok'], saved)
        notes = {n['value']: n for n in self.read_queue(f) if n['disposition'] == 'undecided'}
        self.assertIn(RULE, notes); self.assertIn(FACT, notes)
        f.items = [notes[RULE], notes[FACT]] + [n for n in notes.values() if n['value'] not in (RULE, FACT)]
        self.call(f); self.begin(f)
        out = self.dispose(f, [self.propose(notes[RULE], 'Always park the car at the harbour.'), self.promote(notes[FACT], FACT + '.')] +
                              [self.choice(n, 'superseded') for n in f.items[2:]])
        self.assertTrue(out['ok'], out); self.assertEqual(len(out['data']['saved']['records']), 2)
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        # At once, before the chores have run again: the list no longer serves what this chat has just saved.
        at_once = self.history(f)
        self.assertNotIn(RULE, [x['text'] for x in at_once['items']]); self.assertNotIn(FACT, [x['text'] for x in at_once['items']])
        self.assertEqual(at_once['notes_waiting'], 3)
        # Further down the list: skip passes over groups from the top.
        self.assertEqual([x['text'] for x in self.history(f, skip=1)['items']], [x['text'] for x in at_once['items']][1:])
        self.assertEqual(self.history(f, skip=50)['items'], [])
        status = self.chores(f)
        after = self.history(f)
        self.assertEqual([x['text'] for x in after['items']], [x['text'] for x in at_once['items']])
        self.assertNotIn(RULE, [x['text'] for x in after['items']]); self.assertNotIn(FACT, [x['text'] for x in after['items']])
        self.assertEqual(after['notes_waiting'], 3); self.assertEqual(after['review']['proposals_waiting'], 1)
        # What the week's numbers say (the chores' report, health, the control panel's data).
        self.assertEqual({k: status['passes_week'][k] for k in ('passes', 'promoted', 'proposed', 'nothing_learned')},
                         {'passes': 1, 'promoted': 1, 'proposed': 1, 'nothing_learned': False})
        import memory_v65_health_report as health
        review = f.module.load_module('pm801_test_review', 'memory_v70_person_review.py')
        reader = review.prepare_core(f.module, f.core.L, f.db, seconds=20)
        reader.request = {k: f.identity[k] for k in ('project_id', 'store_epoch')}
        part = health.tidy_up_part(reader, f.core.now())
        self.assertEqual((part['promoted'], part['proposed'], part['proposals_waiting'], part['notes_waiting']), (1, 1, 1, 3))
        self.assertIn('1 saved as lasting memory, 1 proposed', part['line']); self.assertIn('3 earlier note(s) wait', part['line'])
        panel_data = f.module.load_module('pm801_test_panel', 'memory_v70_panel_data.py')
        summary = panel_data.summary(f.module, f.core.L, f.memory.parent)
        self.assertFalse(summary.get('problems'), summary.get('problems'))
        numbers = summary['tidy_up']
        self.assertEqual(numbers['learned'], {'promoted': 1, 'proposed': 1, 'records': 2, 'remembered': 0})
        self.assertEqual(numbers['waiting']['notes_waiting'], 3); self.assertEqual(numbers['proposals_waiting'], 1)
        self.assertEqual(numbers['proposals_max'], 20); self.assertFalse(numbers['nothing_learned'])
        self.assertEqual([(p['state'], p['promoted'], p['proposed']) for p in numbers['passes']], [('done', 1, 1)])

    def test_while_review_is_full_the_list_serves_facts_and_what_was_said_as_constraints_waits(self):
        f = self.source_done(1); old_checkpoints(f, PILE); self.chores(f)
        self.setting(f, 'review_proposals_max: 1')
        self.call(f, capture=True); self.prepare_here(f)
        self.assertEqual(self.history(f)['items'][0]['field'], 'user_constraints')
        # One proposal fills this project's Review (the limit is 1 here).
        self.read_queue(f); self.call(f); self.begin(f)
        out = self.dispose(f, [self.propose(f.items[0], 'A rule of this project.')]); self.assertTrue(out['ok'], out)
        self.assertTrue(self.end(f)['ok'])
        listed = self.history(f)
        self.assertEqual(listed['review']['room'], 0); self.assertIn('Review is full', listed['review']['note'])
        self.assertEqual({x['field'] for x in listed['items']}, {'evidence', 'open_questions'})
        self.assertEqual(listed['notes_waiting'], 5)                 # the constraints still count as waiting

    def test_the_history_source_takes_no_cursor_and_says_when_the_list_is_not_ready(self):
        f = self.source_done(1); self.call(f, capture=True); self.prepare_here(f)
        listed = self.history(f)
        self.assertFalse(listed['ready']); self.assertEqual(listed['items'], []); self.assertIn('still being prepared', listed['not_ready'])
        request = {k: v for k, v in self.base(f).items() if k not in {'operation_id', 'task_fence'}}
        self.call(f)
        bad = f.core.execute('consolidation_queue', {**request, 'source': 'history',
                                                    'cursor': {'checkpoint_id': 'CP-x', 'payload_sha256': '0' * 64, 'item_offset': 0}})
        self.assertFalse(bad['ok'], bad); self.assertEqual(bad['error']['code'], 'VALIDATION_ERROR')
        self.call(f)
        bad = f.core.execute('consolidation_queue', {**request, 'skip': 3})          # skip belongs to the history source
        self.assertFalse(bad['ok'], bad); self.assertEqual(bad['error']['code'], 'VALIDATION_ERROR')
        self.call(f)
        bad = f.core.execute('consolidation_queue', {**request, 'source': 'everything'})
        self.assertFalse(bad['ok'], bad); self.assertEqual(bad['error']['code'], 'VALIDATION_ERROR')


if __name__ == '__main__':
    import unittest
    unittest.main()
