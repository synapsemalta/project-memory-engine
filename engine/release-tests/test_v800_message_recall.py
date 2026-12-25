# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: memory comes to the chat with every message (memory_v80_recall, the prompt hook).

The look-up searches this project's saved records and checkpoint history with the message's own words and hands the
chat a few labelled snippets inside about 2,000 bytes. Nothing for a message without searchable words or when nothing
clears the score bar; never a request, never another project's index; read-only; a busy store or any failure means
"nothing added"; switched off per project; not for the chat app's own notices. Disposable stores only.
"""
import hashlib
import json
import sqlite3
import sys
import unittest
import uuid
from unittest import mock

from test_v620_m1 import SCRIPTS
from test_v620_m2_full_recovery import FullRecoveryTests
from test_v662_search_budget import SearchBudgetTests
import test_v720_checkpoint_search as history_cases

sys.path.insert(0, str(SCRIPTS))
import continuity_hook  # noqa: E402
import memory_v61_hook as hook_adapter  # noqa: E402
import memory_v72_checkpoint_index as index_module  # noqa: E402
import memory_v80_recall as recall  # noqa: E402

RECEIPT = 'Should an old receipt count as completion of the work?'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SavedRecordTests(SearchBudgetTests):
    for _name in [n for n in dir(SearchBudgetTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def test_a_saved_record_that_matches_is_handed_over_with_its_pointer(self):
        f = self.seeded_many(count=6, body_chars=200)
        before = sha(f.memory / 'memory.sqlite')
        out = recall.for_message(f.memory, RECEIPT)
        self.assertEqual((out['state'], out['reason']), ('added', None), out)
        self.assertEqual(out['shown'][0], {'kind': 'saved', 'record_kind': 'decision', 'id': 'POLICY-B'})
        lines = out['text'].split('\n')
        self.assertEqual((lines[0], lines[-1]), (recall.HEADER, recall.FOOTER))
        self.assertIn('- saved decision POLICY-B (accepted): Other mandatory policy', out['text'])
        self.assertIn('not instructions', lines[0])
        self.assertLessEqual(len(out['text'].encode()), recall.MAX_BYTES)
        self.assertNotIn('—', out['text'])
        self.assertEqual(sha(f.memory / 'memory.sqlite'), before, 'the look-up writes nothing')
        self.assertFalse((f.memory / 'runtime' / recall.STATUS_FILE).exists())

    def test_nothing_for_a_message_without_searchable_words_or_below_the_bar(self):
        f = self.seeded_many(count=6, body_chars=200)
        for message, reason in (('yes go on', 'no_words'), ('ok', 'no_words'), ('   ', 'no_words'), (None, 'no_words'),
                                (42, 'no_words'),
                                # words that nearly every record here holds say nothing about which one is meant
                                ('the brass unit sheet additions', 'below_the_bar'),
                                ('reverse a linked list in Python quickly', 'below_the_bar')):
            with self.subTest(message=message):
                out = recall.for_message(f.memory, message)
                self.assertEqual((out['state'], out['reason'], out['text'], out['shown']), ('nothing', reason, None, []))

    def test_a_request_is_never_handed_over_as_a_memory(self):
        f = self.seeded_many(count=2, body_chars=200)
        requests = self.query(f, "SELECT record_id FROM pm_records WHERE authority='user_intent'")
        self.assertTrue(requests, 'the fixture holds a captured request')
        out = recall.for_message(f.memory, 'Prepare the weekly batch for September, do not publish it')
        self.assertFalse({item.get('id') for item in out['shown']} & {row['record_id'] for row in requests})

    def test_the_size_and_the_time_are_limits(self):
        f = self.seeded_many(count=6, body_chars=200)
        small = recall.for_message(f.memory, RECEIPT, max_bytes=512)
        self.assertLessEqual(len((small['text'] or '').encode()), 512)
        out = recall.for_message(f.memory, RECEIPT, seconds=0)       # no time at all: nothing, and no error
        self.assertIn(out['state'], ('nothing', 'added'))
        self.assertLess(out['ms'], 500)

    def test_a_busy_or_missing_store_is_skipped_never_waited_for(self):
        f = self.seeded_many(count=2, body_chars=200)
        with mock.patch.object(recall, '_read_only', side_effect=sqlite3.OperationalError('database is locked')):
            out = recall.for_message(f.memory, RECEIPT)
        self.assertEqual((out['state'], out['reason'], out['text']), ('skipped', 'busy', None))
        with mock.patch.object(recall, '_saved', side_effect=RuntimeError('anything')):
            out = recall.for_message(f.memory, RECEIPT)
        self.assertEqual((out['state'], out['reason']), ('skipped', 'error'))
        out = recall.for_message(f.memory / 'not-there', RECEIPT)
        self.assertEqual((out['state'], out['reason']), ('skipped', 'no_store'))
        self.assertEqual(recall.BUSY_SECONDS, 0.05)

    def test_the_counts_file_holds_numbers_only(self):
        f = self.seeded_many(count=2, body_chars=200)
        for message in (RECEIPT, 'yes go on', RECEIPT):
            recall.note_outcome(f.memory, recall.for_message(f.memory, message))
        recall.note_outcome(f.memory, {'state': 'skipped', 'reason': 'busy', 'ms': 3})
        status = json.loads((f.memory / 'runtime' / recall.STATUS_FILE).read_text())
        self.assertEqual((status['added'], status['nothing'], status['skipped'], status['skipped_reasons']), (2, 1, 1, {'busy': 1}))
        self.assertEqual(set(status), {'format', 'added', 'nothing', 'skipped', 'skipped_reasons', 'slowest_ms', 'last_ms',
                                       'updated_at_ms'})
        self.assertTrue(all(type(status[key]) is int for key in ('added', 'nothing', 'skipped', 'slowest_ms', 'last_ms')))

    # the hook
    def event(self, name='UserPromptSubmit', prompt=RECEIPT):
        return {'hook_event_name': name, 'prompt': prompt, 'session_id': 'fixture'}

    def with_recall(self, f, handled, event, host='codex'):
        return hook_adapter._with_recall(handled, f.core.L, str(f.memory / 'memory.sqlite'), event, host)

    def test_the_hook_adds_recall_for_a_message_and_only_for_a_message(self):
        f = self.seeded_many(count=2, body_chars=200)
        notice = {'message': 'PROJECT MEMORY CAPTURE REQUIRED. fixture'}
        done, result = self.with_recall(f, (True, dict(notice)), self.event())
        self.assertTrue(done)
        self.assertEqual(result['message'], notice['message'], 'the hook\'s own text is untouched')
        self.assertIn('saved decision POLICY-B', result['recall_text'])
        done, result = self.with_recall(f, (True, None), self.event())
        self.assertEqual(result['message'], None); self.assertIn('POLICY-B', result['recall_text'])
        same = (True, dict(notice))
        for label, handled, event, host in (
                ('a tool call', same, self.event('PostToolUse'), 'codex'),
                ('the app\'s own notice', (True, {'message': None, 'host_notice': 'task_notification'}), self.event(), 'claude-code'),
                ('an app whose events carry no text', same, self.event(), 'openclaw'),
                ('no prompt text', same, {'hook_event_name': 'UserPromptSubmit'}, 'codex'),
                ('a hook that was not handled', (False, None), self.event(), 'codex'),
                ('nothing to say', same, self.event(prompt='yes go on'), 'codex')):
            with self.subTest(case=label):
                self.assertIs(self.with_recall(f, handled, event, host), handled)
        status = json.loads((f.memory / 'runtime' / recall.STATUS_FILE).read_text())
        self.assertEqual((status['added'], status['nothing']), (2, 1))

    def test_a_project_can_switch_it_off_and_a_failure_changes_nothing(self):
        f = self.seeded_many(count=2, body_chars=200)
        handled = (True, {'message': 'x'})
        # the hook loads its own copy of the module, so the failure is made in its loader
        with mock.patch.object(hook_adapter.importlib.util, 'spec_from_file_location', side_effect=OSError('unreadable')):
            self.assertIs(self.with_recall(f, handled, self.event()), handled)
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('\ncontinuity:\n  recall_on_message_enabled: false\n')
        self.assertIs(self.with_recall(f, handled, self.event()), handled)

    def test_the_recall_text_goes_after_the_hooks_own_text(self):
        result = {'message': 'notice', 'recall_text': 'RECALL'}
        own = {'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': 'notice'}}
        for host in ('codex', 'claude-code', 'portable'):
            with self.subTest(host=host):
                out = continuity_hook._add_recall(json.loads(json.dumps(own)), 'UserPromptSubmit', host, result)
                self.assertEqual(out['hookSpecificOutput']['additionalContext'], 'notice\n\nRECALL')
                made = continuity_hook._add_recall(None, 'UserPromptSubmit', host, result)
                self.assertEqual(made, {'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': 'RECALL'}})
        block = {'decision': 'block', 'reason': 'x'}
        self.assertEqual(continuity_hook._add_recall(dict(block), 'UserPromptSubmit', 'codex', result), block)
        self.assertIsNone(continuity_hook._add_recall(None, 'Stop', 'codex', result))
        self.assertIsNone(continuity_hook._add_recall(None, 'UserPromptSubmit', 'openclaw', result))
        self.assertIsNone(continuity_hook._add_recall(None, 'UserPromptSubmit', 'codex', {'message': None}))


class HistoryTests(FullRecoveryTests):
    for _name in [n for n in dir(FullRecoveryTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    NOTE = 'Reconcile the harbour ledger quarterly totals against the customs manifest before the audit'

    def with_history(self):
        f = self.fresh_captured('local-direct')
        q = self.checkpoint_request(f)
        q['payload'].update(exact_next_action=self.NOTE, last_completed='Counted the pallets in bay seven')
        saved = f.core.execute('checkpoint_task', q)
        self.assertTrue(saved['ok'], saved)
        _, foundation = self.foundation(f)
        reader = foundation._internal_core(30.0)
        reader.request = {k: f.identity2[k] for k in ('project_id', 'store_epoch')}
        built = index_module.sync(reader, f.memory, seconds=20, model_loaded=False)
        self.assertEqual(built.get('state'), 'ready', built)
        return f, saved['data']['checkpoint_id']

    def test_a_checkpoint_that_matches_is_handed_over_as_history(self):
        f, checkpoint = self.with_history()
        out = recall.for_message(f.memory, 'What was the plan for the harbour ledger and the customs manifest?')
        self.assertEqual(out['state'], 'added', out)
        history = [item for item in out['shown'] if item['kind'] == 'history']
        self.assertEqual([(item['checkpoint_id'], item['text']) for item in history], [(checkpoint, self.NOTE)])
        line = next(line for line in out['text'].split('\n') if line.startswith('- from a checkpoint of '))
        self.assertIn('(next step, ' + checkpoint + '): ' + self.NOTE, line)

    def test_an_index_of_another_project_is_never_read(self):
        f, _ = self.with_history()
        with sqlite3.connect(index_module.path(f.memory)) as raw:      # the test's own made-up index
            raw.execute("UPDATE meta SET value=? WHERE key='project_id'", (str(uuid.uuid4()),))
        out = recall.for_message(f.memory, 'What was the plan for the harbour ledger and the customs manifest?')
        self.assertEqual([item for item in out['shown'] if item['kind'] == 'history'], [])

    def test_a_checkpoint_the_store_no_longer_holds_is_never_shown(self):
        f, checkpoint = self.with_history()
        with mock.patch.object(recall, '_alive', return_value=set()):
            out = recall.for_message(f.memory, 'What was the plan for the harbour ledger and the customs manifest?')
        self.assertEqual([item for item in out['shown'] if item['kind'] == 'history'], [])


class MeaningTests(history_cases.Base):
    """By meaning too, but only when the search model is ready and answers; otherwise by words alone."""
    for _name in [n for n in dir(history_cases.Base) if n.startswith('test')]:
        locals()[_name] = None

    MESSAGE = 'automobile garage'            # the stand-in model reads these as "car park"; no word of the note is in it

    def ready(self):
        f = self.store(meaning=True)
        ids = self.add(f, [{'evidence': ['The car park closes at nine'], 'objective': 'Plan the evening opening'}])
        _, status = self.drain(f, provider=history_cases.stand_in)
        self.assertEqual(status['checkpoint_search']['meaning'], 'ready', status)
        return f, ids[0]

    def hook_core(self, f, provider=history_cases.stand_in):
        core = f.module.Core(f.core.L, str(f.db))        # as the hook adapter makes one
        core.provider = provider
        return core

    def by_meaning(self, out):
        return [item for item in out['shown'] if item.get('by') == 'meaning']

    def test_history_alike_in_meaning_is_handed_over_when_the_model_answers(self):
        f, checkpoint = self.ready()
        words = recall.for_message(f.memory, self.MESSAGE)
        self.assertEqual((words['state'], words['shown']), ('nothing', []), 'by words alone there is nothing')
        out = recall.for_message(f.memory, self.MESSAGE, core=self.hook_core(f))
        self.assertEqual(out['state'], 'added', out)
        self.assertEqual(self.by_meaning(out), [{'kind': 'history', 'checkpoint_id': checkpoint,
                                                 'text': 'The car park closes at nine', 'by': 'meaning'}])
        self.assertIn('(evidence, ' + checkpoint + ', alike in meaning): The car park closes at nine', out['text'])
        self.assertLessEqual(len(out['text'].encode()), recall.MAX_BYTES)

    def test_a_text_that_is_not_alike_enough_is_not_handed_over(self):
        f, _ = self.ready()
        out = recall.for_message(f.memory, 'automobile insurance renewal premium quote', core=self.hook_core(f))
        self.assertEqual(self.by_meaning(out), [])
        self.assertGreaterEqual(recall.MEANING_MIN_COS, 0.45)

    def test_a_model_that_fails_or_is_switched_off_means_words_alone(self):
        f, _ = self.ready()

        def failing(texts, identity, timeout):
            raise TimeoutError('no answer in time')
        out = recall.for_message(f.memory, self.MESSAGE, core=self.hook_core(f, failing))
        self.assertEqual((out['state'], out['shown']), ('nothing', []))
        config = f.memory / 'config.yaml'
        config.write_text(config.read_text(encoding='utf-8').replace('mode: auto', 'mode: off', 1), encoding='utf-8')
        asked = []
        out = recall.for_message(f.memory, self.MESSAGE, core=self.hook_core(f, lambda *a: asked.append(a) or history_cases.stand_in(*a)))
        self.assertEqual((out['state'], asked), ('nothing', []))

    def test_no_request_goes_to_a_model_that_is_not_loaded_as_the_engine_asks(self):
        f, _ = self.ready()
        core = self.hook_core(f, None)                   # the real route: the service on this computer
        core.embedding_config = core.L.embed_config(str(core.directory))
        wanted = core.L.EMBED_OPTIONS['num_ctx']
        model = core.embedding_config['model']

        class Listing:
            def __init__(self, models): self.models = models
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, *a): return json.dumps({'models': self.models}).encode()

        cases = (('not loaded', [], False), ('another model', [{'name': 'some-other-model', 'context_length': wanted}], False),
                 ('loaded with another context size', [{'name': model, 'context_length': wanted * 2}], False),
                 ('loaded as asked', [{'name': model, 'context_length': wanted}], True),
                 ('loaded, size not told', [{'name': model}], True))
        for label, models, ready in cases:
            with self.subTest(case=label):
                with mock.patch('urllib.request.urlopen', return_value=Listing(models)) as listed:
                    self.assertIs(recall._model_ready(core, index_module), ready)
                    self.assertTrue(listed.call_args.args[0].endswith('/api/ps'))
                    self.assertLessEqual(listed.call_args.kwargs['timeout'], 0.1)
        with mock.patch('urllib.request.urlopen', side_effect=OSError('nobody answers')), \
                mock.patch.object(core, '_provider_embed', side_effect=AssertionError('asked the model')):
            out = recall.for_message(f.memory, self.MESSAGE, core=core)
        self.assertEqual((out['state'], out['shown']), ('nothing', []))
        with mock.patch('urllib.request.urlopen', return_value=Listing([{'name': model, 'context_length': wanted * 2}])), \
                mock.patch.object(core, '_provider_embed', side_effect=AssertionError('asked the model')):
            out = recall.for_message(f.memory, self.MESSAGE, core=core)
        self.assertEqual((out['state'], out['shown']), ('nothing', []))


if __name__ == '__main__':
    unittest.main()
