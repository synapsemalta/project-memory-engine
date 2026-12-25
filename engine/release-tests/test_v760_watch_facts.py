# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.6.0: what the engine adds to the watcher's facts for the new rules. Disposable folders only.

- W22: when each chat last reached its memory (watch-events.json, at most once a minute, never a chat ID or text).
- W18: when the scheduler last asked a chat for a checkpoint (watch-facts.json chats, last_request_ms).
- W21 and W18: settings that drifted (names only) and whether automatic checkpoints are on.
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from test_v620_m1 import SCRIPTS

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


facts = load('pm760_watch_facts', 'memory_v75_watch_facts.py')


class LastCallTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.memory = Path(os.path.realpath(self.folder.name)) / 'project_memory'
        (self.memory / 'runtime').mkdir(parents=True)
        self.clock = [1793700000000]
        self.core = SimpleNamespace(directory=self.memory, now=lambda: self.clock[0])
        self.request = {'task_run_id': str(uuid.uuid4()), 'host_session_key': 'codex:fixture-thread'}
        self.path = self.memory / 'runtime' / 'watch-events.json'

    def task(self):
        return json.loads(self.path.read_text())['tasks'][facts.digest(self.request['task_run_id'])]

    def test_a_chat_reaching_its_memory_is_noted_at_most_once_a_minute(self):
        facts.record_call(self.core, 'search_saved', self.request, {'ok': True, 'data': {}})
        first = self.task()
        self.assertEqual(first['last_call_ms'], self.clock[0])
        self.assertEqual(first['chat'], facts.digest('codex:fixture-thread'))
        written = self.path.read_bytes()
        self.clock[0] += 30000
        facts.record_call(self.core, 'request_status', self.request, {'ok': True, 'data': {}})
        self.assertEqual(self.path.read_bytes(), written, 'not again within a minute')
        self.clock[0] += 31000
        facts.record_call(self.core, 'checkpoint_task', self.request, {'ok': True, 'data': {}})
        self.assertEqual(self.task()['last_call_ms'], self.clock[0])
        self.assertNotIn('fixture-thread', self.path.read_text())

    def test_search_and_catch_up_replies_are_measured_for_the_cost_meter(self):
        """7.6.0: count, total and largest reply size per app and operation; never the text."""
        reply = {'ok': True, 'data': {'relevant': [{'id': 'DEC-1', 'content': {'summary': 'x' * 400}}]}}
        facts.record_call(self.core, 'search_saved', self.request, reply)
        self.clock[0] += 1000
        facts.record_call(self.core, 'search_saved', self.request, dict(reply, data={'relevant': []}))
        facts.record_call(self.core, 'prepare_context', self.request, {'ok': True, 'data': {'required': []}})
        facts.record_call(self.core, 'search_saved', self.request, {'ok': False, 'error': {'code': 'STALE_REQUEST'}})
        panel = dict(self.request, host_session_key='search:panel:abc')
        facts.record_call(self.core, 'search_memory', panel, reply)
        sizes = json.loads(self.path.read_text())['sizes']
        self.assertEqual(set(sizes), {'codex:search_saved', 'codex:prepare_context'})
        search = sizes['codex:search_saved']
        self.assertEqual(search['count'], 2)
        self.assertGreater(search['largest'], 400)
        self.assertLess(search['total'] - search['largest'], search['largest'])
        self.assertNotIn('xxxx', self.path.read_text(), 'sizes only, never the reply')

    def test_the_persons_own_searches_in_the_panel_are_never_counted(self):
        """8.1.0: the panel's search asks every project with a small budget; its budget notes are no chat's."""
        noted = {'ok': True, 'data': {'budget_note': {'ceiling_bytes': 139264, 'granted_max_bytes': 22323}}}
        panel = {'host_session_key': 'search:panel:abc', 'agent_id': 'root'}
        for _ in range(4):
            facts.record_call(self.core, 'search_memory', panel, noted)
        self.assertFalse(self.path.exists(), 'three of them in a row would warn that memory ran out of room')
        facts.record_call(self.core, 'search_memory', dict(panel, host_session_key='codex:fixture-thread'), noted)
        # 8.2.0: a call that names no task is kept under its chat
        self.assertEqual(json.loads(self.path.read_text())['tasks'][facts.digest('codex:fixture-thread')]['budget_notes']['run'], 1)

    def test_hook_bookkeeping_is_not_a_memory_call(self):
        facts.record_call(self.core, 'hook_event', self.request, {'ok': True, 'data': {}})
        self.assertFalse(self.path.exists())

    def test_a_refusal_still_counts_and_notes_the_call(self):
        facts.record_call(self.core, 'commit_memory', self.request, {'ok': False, 'error': {'code': 'VALIDATION_ERROR'}})
        task = self.task()
        self.assertEqual(task['codes']['VALIDATION_ERROR']['count'], 1)
        self.assertEqual(task['last_call_ms'], self.clock[0])


class SettingsFactsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        base = Path(os.path.realpath(self.folder.name))
        self.root = base / 'Project'
        (self.root / 'project_memory' / 'runtime').mkdir(parents=True)
        self.settings_path = base / 'setup' / 'settings.json'
        self.settings_path.parent.mkdir()
        self.core = SimpleNamespace(directory=self.root / 'project_memory', now=lambda: 1793700000000)
        owned = sys.modules.get('memory_v70_settings') or __import__('memory_v70_settings')
        self.owned = owned
        real = owned.settings_file
        owned.settings_file = lambda: self.settings_path
        self.addCleanup(setattr, owned, 'settings_file', real)
        owned._CACHE.clear()

    def write(self, values, config=None):
        key = self.owned.project_key(self.root)
        self.settings_path.write_text(json.dumps({'format': self.owned.FORMAT, 'projects': {
            key: {'values': values, 'revision': 1, 'updated_ms': 1, 'updated_by': 'control_panel'}}}))
        if config is not None:
            (self.root / 'project_memory' / 'config.yaml').write_text(config)
        self.owned._CACHE.clear()

    def test_drifted_settings_are_named_and_nothing_else(self):
        self.write({'continuity.enabled': 'maybe', 'continuity.checkpoint_target_bytes': 8192},
                   'continuity:\n  checkpoint_target_bytes: 4096\n')
        out = facts._settings(self.core)
        self.assertEqual(out['invalid'], ['continuity.enabled'])
        self.assertEqual(out['outside_edits'], ['continuity.checkpoint_target_bytes'])
        self.assertIs(out['checkpoints_on'], True, 'an ignored value falls back to the default (on)')

    def test_checkpoints_switched_off_by_the_person(self):
        self.write({'continuity.enabled': False})
        out = facts._settings(self.core)
        self.assertEqual((out['invalid'], out['outside_edits'], out['checkpoints_on']), ([], [], False))


class CoworkFactsTests(unittest.TestCase):
    def test_a_cowork_memory_call_writes_the_facts_at_most_every_two_seconds(self):
        """7.6.0: Cowork has no hooks, so nothing refreshed its watcher facts."""
        from test_v620_m1 import M1Fixture

        class Case(M1Fixture):
            def runTest(self):
                pass
        case = Case()
        self.addCleanup(case.doCleanups)
        f = case.fixture()
        path = f.db.parent / 'runtime' / 'watch-facts.json'
        case.api(f, 'health_status', host_session_key='codex:fixture-chat')
        self.assertFalse(path.exists(), 'a Codex call leaves that to its hooks')
        case.api(f, 'health_status', host_session_key='cowork:fixture-chat')
        data = json.loads(path.read_text())
        self.assertEqual(data['event'], {'name': 'cowork_call', 'app': 'cowork', 'chat': facts.digest('cowork:fixture-chat')})
        written = data['written_ms']
        # 7.8.0: "within 2 seconds" is measured on the store's own clock (core.now()) from the file's last write, so
        # the next calls name their time: a call that takes more than 2 seconds on a slower machine cannot decide it.
        last_write = int(path.stat().st_mtime * 1000)
        f.core.clock = lambda: last_write + 1000
        case.api(f, 'health_status', host_session_key='cowork:fixture-chat')
        self.assertEqual(json.loads(path.read_text())['written_ms'], written, 'not again within 2 seconds')
        f.core.clock = lambda: last_write + 2500
        case.api(f, 'health_status', host_session_key='cowork:fixture-chat')
        self.assertEqual(json.loads(path.read_text())['written_ms'], last_write + 2500, 'again once 2 seconds have passed')
        self.assertNotIn('fixture-chat', path.read_text())


class ChatFactsTests(unittest.TestCase):
    def test_each_chat_says_when_it_was_last_asked_for_a_checkpoint(self):
        import test_v650_claude_collector as collector_cases
        import test_v650_lifecycle as lifecycle_cases
        # 7.8.0: the set-up and the hooks with the engine's patient clock: on a slower machine a hook that ran out of
        # its 5 seconds could not read the continuity store for the facts (part 'continuity' missing).
        self.enterContext(collector_cases.patient_engine())
        helper = lifecycle_cases.LifecycleTests()
        self.addCleanup(helper.doCleanups)
        f, b = helper.setup_lifecycle()
        b.sample(f, 100000)
        helper.ok(f, 'UserPromptSubmit')
        b.sample(f, 400000)
        helper.ok(f, 'PostToolUse')
        data = json.loads((f.db.parent / 'runtime' / 'watch-facts.json').read_text())
        self.assertNotIn('continuity', [m.get('part') for m in data.get('missing') or []])
        asked = [c for c in data['chats'] if c.get('checkpoint_requests')]
        for chat in asked:
            oldest = min(v['oldest_ms'] for v in chat['checkpoint_requests'].values())
            self.assertGreaterEqual(chat['last_request_ms'], oldest)
        self.assertTrue(all(type(c.get('last_request_ms', 0)) is int for c in data['chats']))


if __name__ == '__main__':
    unittest.main()
