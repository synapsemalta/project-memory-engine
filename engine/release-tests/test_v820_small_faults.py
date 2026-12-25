# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.2.0: small faults of 8.1.0, each with the test that finds it again. Disposable stores and synthetic host input only.

- The watcher said 'memory cannot save' for a day after one call that named its scope wrongly. The engine now keeps
  why a memory took no save (a closed reason) and when a chat last saved, and keeps a call without a task under its chat.
- The watcher is told how much a chat added since its last checkpoint, so a pause no longer looks like a missed one.
- Two tool calls at once could end in a hook error, because both sides of the watch noted the same event.
- A save refused for a missing task_fence told the chat to repeat the call; under the old operation_id that is refused.
- A fact saved with 'remember' was found by its meaning only after the next background run, up to ten minutes later.
"""
import contextlib
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from test_v620_m1 import M1Fixture, SCRIPTS
import test_v650_lifecycle as lifecycle_cases
import test_v810_remember as remember_cases

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import memory_v65_background as background  # noqa: E402


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


facts = load('pm820_watch_facts', 'memory_v75_watch_facts.py')
NOW = 1797960000000


class WhyNothingWasSavedTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.memory = Path(os.path.realpath(self.folder.name)) / 'project_memory'
        (self.memory / 'runtime').mkdir(parents=True)
        self.clock = [NOW]
        self.core = SimpleNamespace(directory=self.memory, now=lambda: self.clock[0])
        self.request = {'task_run_id': str(uuid.uuid4()), 'host_session_key': 'codex:fixture-thread'}
        self.path = self.memory / 'runtime' / 'watch-events.json'

    def tasks(self):
        return json.loads(self.path.read_text(encoding='utf-8'))['tasks']

    def task(self):
        return self.tasks()[facts.digest(self.request['task_run_id'])]

    def refuse(self, operation='commit_memory', code='SCOPE_MISMATCH', **details):
        facts.record_call(self.core, operation, self.request, {'ok': False, 'error': {'code': code, 'details': details}})

    def test_the_reason_of_a_refusal_is_kept_only_when_it_is_one_of_the_closed_ones(self):
        self.refuse()
        self.assertEqual(self.task()['codes']['SCOPE_MISMATCH']['reasons'], {}, 'a call that named its scope wrongly')
        self.refuse(reason='somebody wrote this')
        self.assertEqual(self.task()['codes']['SCOPE_MISMATCH']['reasons'], {})
        self.assertNotIn('somebody', self.path.read_text(encoding='utf-8'))
        self.clock[0] += 5000
        self.refuse(reason='memory_copied')
        self.assertEqual(self.task()['codes']['SCOPE_MISMATCH']['reasons'], {'memory_copied': NOW + 5000})
        self.clock[0] += 5000
        self.refuse()
        item = self.task()['codes']['SCOPE_MISMATCH']
        self.assertEqual((item['count'], item['last_ms'], item['reasons']), (4, NOW + 10000, {'memory_copied': NOW + 5000}),
                         'a later call with a wrong scope does not make the copy younger')

    def test_a_save_that_went_through_is_noted_by_kind_and_a_refused_one_is_not(self):
        for step, (operation, kind) in enumerate((('checkpoint_task', 'checkpoint'), ('commit_memory', 'record'), ('request_complete', 'record'))):
            self.clock[0] = NOW + step * 1000
            facts.record_call(self.core, operation, self.request, {'ok': False, 'error': {'code': 'STALE_REQUEST'}})
            before = self.task().get('saved_ms') or {}
            self.assertNotEqual(before.get(kind), self.clock[0])
            facts.record_call(self.core, operation, self.request, {'ok': True, 'data': {}})
            self.assertEqual(self.task()['saved_ms'][kind], self.clock[0])
        self.assertEqual(self.task()['saved_ms'], {'checkpoint': NOW, 'record': NOW + 2000})

    def test_a_call_without_a_task_is_kept_under_its_chat(self):
        for chat in ('codex:one', 'claude-code:two'):
            facts.record_call(self.core, 'search_saved', {'host_session_key': chat}, {'ok': False, 'error': {'code': 'VALIDATION_ERROR'}})
        found = {entry['chat']: (entry['app'], entry['codes']['VALIDATION_ERROR']['count']) for entry in self.tasks().values()}
        self.assertEqual(found, {facts.digest('codex:one'): ('codex', 1), facts.digest('claude-code:two'): ('code', 1)})

    def test_how_much_a_chat_added_is_told_only_when_it_is_measured(self):
        def work(**state):
            conn = sqlite3.connect(':memory:')
            self.addCleanup(conn.close)
            conn.executescript("""CREATE TABLE pm65_watch(watch_key,host_session_key,task_run_id,state_json,updated_ms);
                CREATE TABLE pm65_checkpoint_requests(watch_key,state,created_ms);
                CREATE TABLE pm65_recovery_ledger(watch_key,state,allowance_json,charged_bytes,created_ms);
                CREATE TABLE checkpoints(host_session_key,payload_json,created_ts);""")
            conn.execute('INSERT INTO pm65_watch VALUES(?,?,?,?,?)', ('w', 'codex:fixture-thread', 't', json.dumps(state), NOW))
            return facts._chats(self.core, conn, NOW, time.monotonic() + 5)['w']['work']
        measured = dict(tool_gap=12, meter_available=True, fallback_active=False, growth_upper_bound_tokens=900, interval_tokens=4000)
        self.assertEqual(work(**measured), {'tools': 12, 'grown': 900, 'step': 4000})
        self.assertEqual(work(**dict(measured, fallback_active=True)), {'tools': 12}, 'it asks by the count of tool calls')
        self.assertEqual(work(**dict(measured, meter_available=False)), {'tools': 12})
        self.assertEqual(work(**dict(measured, awaiting_baseline_after_sequence=3)), {'tools': 12}, 'nothing to compare with yet')
        self.assertEqual(work(), {})


class SameEventTwiceTests(M1Fixture):
    for _name, _fn in vars(lifecycle_cases.LifecycleTests).items():
        if callable(_fn) and not _name.startswith('test_'):
            locals()[_name] = _fn

    def test_an_event_the_recovery_side_noted_already_does_not_fail_the_hook(self):
        f, _ = self.setup_lifecycle()
        self.ok(f, 'PostToolUse', 'call-first')
        key = self.query(f, 'SELECT watch_key FROM pm65_watch', plane='continuity')[0]['watch_key']
        with contextlib.closing(sqlite3.connect(f.memory / 'runtime/continuity.sqlite')) as conn:
            conn.execute('INSERT INTO pm65_host_observations(watch_key,event_id,event_name,observed_ms,metadata_json) VALUES(?,?,?,?,?)',
                         (key, 'call-second', 'PostToolUse', 1, '{}'))
            conn.commit()
        self.ok(f, 'PostToolUse', 'call-second')
        rows = self.query(f, 'SELECT observed_ms,metadata_json FROM pm65_host_observations WHERE event_id=?', ('call-second',), plane='continuity')
        self.assertEqual(len(rows), 1)
        self.assertGreater(rows[0]['observed_ms'], 1)
        self.assertIn('scheduler_fingerprint', json.loads(rows[0]['metadata_json']), 'the fuller note took its place')


class FoundByMeaningSoonTests(remember_cases.RememberHelpers):
    """The due time of the background run is a file's own time, so the effect is read from there; nothing is started."""

    def due(self, memory):
        return (Path(background._folder(os.fspath(memory))) / background.NEXT_DUE).stat().st_mtime

    def test_the_next_background_run_is_due_at_once(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {'PROJECT_MEMORY_BACKGROUND': 'on'}):
            memory = Path(os.path.realpath(folder)) / 'project_memory'
            (memory / 'runtime').mkdir(parents=True)
            self.assertFalse(background.soon(memory), 'no store, nothing to run')
            (memory / 'memory.sqlite').write_bytes(b'')
            self.assertTrue(background._set_due(os.fspath(memory), time.time() + 600))
            self.assertTrue(background.soon(memory))
            self.assertLessEqual(self.due(memory), time.time() + 1)
            with mock.patch.dict(os.environ, {'PROJECT_MEMORY_BACKGROUND': 'off'}):
                background._set_due(os.fspath(memory), time.time() + 600)
                self.assertFalse(background.soon(memory), 'switched off: nothing is moved')
            self.assertGreater(self.due(memory), time.time() + 300)

    def test_a_remembered_fact_asks_for_it_and_a_checkpoint_alone_does_not(self):
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_BACKGROUND': 'on'}):
            f = self.chat()
            background._set_due(os.fspath(f.memory), time.time() + 600)
            plain = self.remember(f, None)
            self.assertTrue(plain['ok'], plain)
            self.assertGreater(self.due(f.memory), time.time() + 300)
            saved = self.remember(f, [{'kind': 'step', 'summary': remember_cases.FACT}])
            self.assertTrue(saved['ok'], saved)
            self.assertEqual(len(saved['data']['remembered']['records']), 1, saved)
            self.assertLessEqual(self.due(f.memory), time.time() + 1)


if __name__ == '__main__':
    unittest.main()
