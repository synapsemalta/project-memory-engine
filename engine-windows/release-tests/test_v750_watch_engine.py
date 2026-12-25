# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0: the engine half of the live rule watcher, in disposable stores.

The recovery must-have floor (a complete baseline with no fresh reading of the chat's size is no longer refused),
the way-out refusal accounted in the ledger, the watcher's raised limits, the refusal counter and the facts file.
Synthetic numbers and fixture chats only.
"""
import hashlib
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from test_v620_m1 import M1Fixture, SCRIPTS
import test_v650_recovery_guard as guard_cases
import test_v650_recovery_meter_refresh as refresh_cases
import test_v650_lifecycle as lifecycle_cases


def load(name, filename):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


limits = load('pm750_test_limits', 'memory_v75_watch_limits.py')
facts = load('pm750_test_facts', 'memory_v75_watch_facts.py')
BIG = ['Fixture constraint ' + str(i) + ': ' + ('retain the complete instruction. ' * 70) for i in range(16)]


class MustHaveFloorTests(M1Fixture):
    def fresh(self):
        # Right after a compaction with no reading of the chat's size since: the allowance is the 3,000-byte
        # guess the Claude Code desktop app always got (it runs no status line), and the card used half of it.
        helper = refresh_cases.RecoveryMeterRefreshTests()
        self.addCleanup(helper.doCleanups)
        f = helper.fresh()
        f.refresh = helper
        return f

    def prepare(self, f):
        return f.refresh.prepare(f)[0]

    def events(self, f):
        path = f.db.parent / 'runtime' / 'watch-events.json'
        return json.loads(path.read_text()) if path.exists() else {'tasks': {}}

    def sizes(self, f):
        return [item for task in self.events(f)['tasks'].values() for item in task.get('size', [])]

    def test_complete_baseline_without_a_fresh_reading_comes_within_the_floor(self):
        f = self.fresh()
        out = self.prepare(f)
        self.assertTrue(out['ok'], out)
        self.assertTrue(out['data']['required_complete'])
        floor = out['data']['recovery_budget']['must_have_floor']
        self.assertEqual(floor, {'floor_bytes': 32768, 'used': True, 'standard_max_bytes': 3000})
        ledger = f.cards.ledger(f)
        self.assertEqual(json.loads(ledger['allowance_json'])['max_bytes'], 3000)   # the allowance never grows
        self.assertGreater(ledger['charged_bytes'], 3000)
        self.assertLessEqual(ledger['charged_bytes'], 32768)
        self.assertEqual(ledger['reserved_bytes'], 0)
        self.assertEqual(ledger['state'], 'prepared')
        used = [s for s in self.sizes(f) if s['kind'] == 'must_have_floor_used']
        self.assertEqual(len(used), 1)
        self.assertEqual(used[0]['floor_bytes'], 32768)
        self.assertEqual(used[0]['standard_max_bytes'], 3000)

    def test_must_haves_past_the_floor_name_the_way_out_and_following_it_finishes(self):
        f = self.fresh()
        import memory_v75_watch_limits as engine_limits
        with mock.patch.object(engine_limits, 'must_have_floor', return_value=6000):
            refused = self.prepare(f)
        self.assertFalse(refused['ok'], refused)
        self.assertEqual(refused['error']['code'], 'RECOVERY_BUDGET_EXCEEDED')
        episode = refused['error']['details'].get('episode_id')
        self.assertEqual(refused['error']['details'], {'next_operation': 'recovery_end', 'episode_id': episode})
        self.assertEqual(refused['error']['retry_action'], 'recovery_end_then_prepare_context')
        self.assertNotEqual(refused['data']['recovery_accounting']['state'], 'accounting_unavailable')
        self.assertIn('must_have_floor_exceeded', [s['kind'] for s in self.sizes(f)])
        self.assertEqual(f.cards.ledger(f)['reserved_bytes'], 0)
        end = f.core.execute('recovery_end', guard_cases.RecoveryReadGuardTests().base(f, operation_id=str(uuid.uuid4()),
            episode_id=episode, active_request_ref=f.card_ref, reason='Fixture: the floor was not enough.'))
        self.assertTrue(end['ok'], end)
        out = self.prepare(f)
        self.assertTrue(out['ok'], out)
        self.assertTrue(out['data']['required_complete'])

    def test_a_fresh_full_context_is_still_refused_and_its_way_out_is_accounted(self):
        # A fresh reading that leaves no room is respected: the floor is only for an unknown size.
        helper = guard_cases.RecoveryReadGuardTests()
        self.addCleanup(helper.doCleanups)
        f = helper.fresh(post_used=200000)
        refused = helper.prepare(f)
        self.assertFalse(refused['ok'], refused)
        self.assertEqual(refused['error']['code'], 'RECOVERY_BUDGET_EXCEEDED')
        self.assertEqual(refused['error']['retry_action'], 'recovery_end_then_prepare_context')
        self.assertNotIn('must_have_floor', refused['data'].get('recovery_budget') or {})
        # 7.5.0: the way-out diagnostic is accounted (before, the ledger refused it: accounting_unavailable)
        self.assertNotEqual(refused['data']['recovery_accounting']['state'], 'accounting_unavailable')
        rows = self.query(f, "SELECT operation FROM pm65_recovery_deliveries WHERE operation LIKE 'diagnostic:%'",
                          plane='continuity')
        self.assertEqual([r['operation'] for r in rows], ['diagnostic:prepare_context'])

    def test_a_raised_floor_from_the_watcher_counts_and_a_bad_one_does_not(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(os.path.realpath(folder))
            path, key = root / 'limits.json', str(root)
            path.write_text(json.dumps({'format': 1, 'projects': {key: {'must_have_floor_bytes': {'value': 49152}}}}))
            os.chmod(path, 0o600)
            self.assertEqual(limits.must_have_floor(key, path), 49152)
            path.write_text(json.dumps({'format': 1, 'projects': {key: {'must_have_floor_bytes': {'value': 50000}}}}))
            os.chmod(path, 0o600)
            self.assertEqual(limits.must_have_floor(key, path), 32768)


class WatchLimitsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(os.path.realpath(self.folder.name))
        self.project = self.root / 'project'
        self.project.mkdir()
        self.path = self.root / 'limits.json'

    def write(self, values, mode=0o600):
        self.path.write_text(json.dumps({'format': 1, 'projects': {str(self.project): values}}))
        os.chmod(self.path, mode)

    def test_raises_only_by_the_known_steps_and_never_past_the_maximum(self):
        self.write({'catch_up_max_bytes': {'value': 327680}, 'must_have_floor_bytes': {'value': 65536}})
        self.assertEqual(limits.raised(self.project, 'catch_up_max_bytes', self.path), 327680)
        self.assertEqual(limits.catch_up_ceiling(self.project, {}, 262144, self.path), 327680)
        self.assertEqual(limits.must_have_floor(self.project, self.path), 65536)
        for odd in (393217, 300000, '327680', True, -1, None):
            self.write({'catch_up_max_bytes': {'value': odd}})
            self.assertIsNone(limits.raised(self.project, 'catch_up_max_bytes', self.path), odd)
            self.assertEqual(limits.catch_up_ceiling(self.project, {}, 262144, self.path), 262144)

    def test_the_persons_own_catch_up_size_is_never_overridden(self):
        self.write({'catch_up_max_bytes': {'value': 393216}})
        self.assertEqual(limits.catch_up_ceiling(self.project, {'catch_up_max_bytes': '131072'}, 131072, self.path), 131072)
        self.assertEqual(limits.catch_up_ceiling(self.project, {'catch_up_max_bytes': '262144'}, 262144, self.path), 262144)

    def test_no_file_an_unsafe_file_or_another_project_gives_no_raise(self):
        self.assertIsNone(limits.raised(self.project, 'catch_up_max_bytes', self.path))
        if os.name != 'nt':
            # POSIX only: Windows has no group/other write bits, and its test machines may not create links.
            self.write({'catch_up_max_bytes': {'value': 327680}}, mode=0o666)
            self.assertIsNone(limits.raised(self.project, 'catch_up_max_bytes', self.path))
            self.write({'catch_up_max_bytes': {'value': 327680}})
            link = self.root / 'link.json'
            link.symlink_to(self.path)
            self.assertIsNone(limits.raised(self.project, 'catch_up_max_bytes', link))
        self.write({'catch_up_max_bytes': {'value': 327680}})
        other = self.root / 'other'
        other.mkdir()
        self.assertIsNone(limits.raised(other, 'catch_up_max_bytes', self.path))
        self.path.write_text('{not json')
        os.chmod(self.path, 0o600)
        self.assertIsNone(limits.raised(self.project, 'catch_up_max_bytes', self.path))

    def test_the_read_ceiling_follows_a_raise_for_must_have_reads_only(self):
        requests = load('pm750_test_requests', 'memory_v62_requests.py')
        self.write({'catch_up_max_bytes': {'value': 327680}})
        memory = self.project / 'project_memory'
        memory.mkdir()
        legacy = SimpleNamespace(read_config_block=lambda directory, block: {})
        control = SimpleNamespace(c=SimpleNamespace(L=legacy, directory=memory), f=SimpleNamespace(operation='prepare_context'))
        with mock.patch.object(requests._sibling_limits(), 'limits_file', return_value=self.path):
            self.assertEqual(requests.smart_budget_ceiling(control, 'prepare_context'), 327680)
            self.assertEqual(requests.smart_budget_ceiling(control, 'resume_task'), 327680)
            self.assertEqual(requests.smart_budget_ceiling(control, 'search_memory'), 65536)
        legacy.read_config_block = lambda directory, block: {'catch_up_max_bytes': '196608'}
        with mock.patch.object(requests._sibling_limits(), 'limits_file', return_value=self.path):
            self.assertEqual(requests.smart_budget_ceiling(control, 'prepare_context'), 196608)


class RefusalCounterTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.memory = Path(os.path.realpath(self.folder.name)) / 'project_memory'
        (self.memory / 'runtime').mkdir(parents=True)
        self.clock = [1793700000000]
        self.core = SimpleNamespace(directory=self.memory, now=lambda: self.clock[0])
        self.chat = 'claude-code:fixture-session-one'
        self.request = {'task_run_id': str(uuid.uuid4()), 'host_session_key': self.chat}

    def events(self):
        return json.loads((self.memory / 'runtime' / 'watch-events.json').read_text())

    def test_refusals_count_by_closed_code_under_digests_only(self):
        for _ in range(2):
            facts.record_call(self.core, 'checkpoint_task', self.request, {'ok': False, 'error': {'code': 'FENCE_EXPIRED'}})
            self.clock[0] += 1000
        facts.record_call(self.core, 'hook_event', self.request, {'ok': False, 'error': {'code': 'FENCE_EXPIRED'}})
        facts.record_call(self.core, 'commit_memory', self.request, {'ok': False, 'error': {'code': 'not a code'}})
        state = self.events()
        task = state['tasks'][facts.digest(self.request['task_run_id'])]
        self.assertEqual(task['codes']['FENCE_EXPIRED']['count'], 2)
        self.assertEqual(task['codes']['FENCE_EXPIRED']['operations'], ['checkpoint_task'])
        self.assertEqual(len(task['recent']), 2)
        # the same fingerprint Setup's hook outcome rings keep: SHA-256 of "<host>:<session>", 16 hex digits
        self.assertEqual(task['chat'], hashlib.sha256(b'claude-code:fixture-session-one').hexdigest()[:16])
        self.assertEqual(task['app'], 'code')
        raw = (self.memory / 'runtime' / 'watch-events.json').read_text()
        self.assertNotIn('fixture-session-one', raw)
        self.assertNotIn(self.request['task_run_id'], raw)

    def test_must_have_reads_record_near_misses_notes_in_a_row_and_overflows(self):
        near = {'ok': True, 'data': {'budget_usage': {'granted_max_bytes': 230000},
                                     'budget_note': {'ceiling_bytes': 262144, 'granted_max_bytes': 230000}}}
        facts.record_call(self.core, 'prepare_context', self.request, near)
        facts.record_call(self.core, 'prepare_context', self.request, near)
        task = self.events()['tasks'][facts.digest(self.request['task_run_id'])]
        self.assertEqual(task['budget_notes']['run'], 2)
        self.assertEqual([s['kind'] for s in task['size']], ['catch_up_near_ceiling'] * 2)
        facts.record_call(self.core, 'prepare_context', self.request, {'ok': True, 'data': {}})
        self.assertEqual(self.events()['tasks'][facts.digest(self.request['task_run_id'])]['budget_notes']['run'], 0)
        over = {'ok': False, 'error': {'code': 'CONTEXT_INCOMPLETE', 'details': {'minimum_required_bytes': 300000}}}
        facts.record_call(self.core, 'prepare_context', self.request, over)
        task = self.events()['tasks'][facts.digest(self.request['task_run_id'])]
        self.assertEqual(task['size'][-1], {'kind': 'catch_up_exceeded', 'at_ms': self.clock[0],
                                            'operation': 'prepare_context', 'needed_bytes': 300000})

    def test_the_file_stays_bounded(self):
        for i in range(60):
            request = {'task_run_id': str(uuid.uuid4()), 'host_session_key': 'codex:fixture-' + str(i)}
            for code in ('FENCE_EXPIRED', 'STALE_REQUEST', 'CONTEXT_INCOMPLETE'):
                facts.record_call(self.core, 'commit_memory', request, {'ok': False, 'error': {'code': code}})
            self.clock[0] += 10
        path = self.memory / 'runtime' / 'watch-events.json'
        self.assertLessEqual(path.stat().st_size, facts.MAX_EVENTS_BYTES)
        self.assertLessEqual(len(self.events()['tasks']), facts.MAX_TASKS)

    @unittest.skipIf(os.name == 'nt', 'a folder link needs privileges on Windows test machines')
    def test_a_missing_or_linked_runtime_folder_is_left_alone(self):
        (self.memory / 'runtime').rmdir()
        facts.record_call(self.core, 'checkpoint_task', self.request, {'ok': False, 'error': {'code': 'FENCE_EXPIRED'}})
        self.assertFalse((self.memory / 'runtime').exists())
        elsewhere = self.memory.parent / 'elsewhere'
        elsewhere.mkdir()
        (self.memory / 'runtime').symlink_to(elsewhere)
        facts.record_call(self.core, 'checkpoint_task', self.request, {'ok': False, 'error': {'code': 'FENCE_EXPIRED'}})
        self.assertEqual(list(elsewhere.iterdir()), [])


class FactsFileTests(M1Fixture):
    def setup(self):
        helper = lifecycle_cases.LifecycleTests()
        self.addCleanup(helper.doCleanups)
        f, b = helper.setup_lifecycle()
        f.helper = helper
        return f, b

    def facts(self, f):
        return json.loads((f.db.parent / 'runtime' / 'watch-facts.json').read_text())

    def test_a_hook_call_writes_bounded_content_free_facts(self):
        f, b = self.setup()
        b.sample(f, 100000)
        f.helper.ok(f, 'SessionStart', source='startup')
        path = f.db.parent / 'runtime' / 'watch-facts.json'
        self.assertTrue(path.is_file())
        self.assertLessEqual(path.stat().st_size, facts.MAX_FACTS_BYTES)
        data = self.facts(f)
        self.assertEqual(data['format'], 1)
        self.assertEqual(data['event']['name'], 'SessionStart')
        self.assertEqual(data['event']['app'], 'codex')
        chat = hashlib.sha256(b'codex:m1-fixture-chat').hexdigest()[:16]
        self.assertEqual(data['event']['chat'], chat)
        # 7.5.0 Windows build (W36): if the chat is ever absent again, say what the facts named as missing
        self.assertIn(chat, [c['chat'] for c in data['chats']],
                      {'missing': data.get('missing'), 'elapsed_ms': data.get('elapsed_ms')})
        self.assertIn('jobs', data)
        self.assertIn('rules', data)
        raw = path.read_text()
        for private in ('m1-fixture-chat', f.identity['task_run_id'], str(f.db.parent)):
            self.assertNotIn(private, raw)

    def test_writes_are_spaced_unless_the_event_matters_and_never_change_the_hook(self):
        f, b = self.setup()
        b.sample(f, 100000)
        f.helper.ok(f, 'SessionStart', source='startup')
        first = self.facts(f)['written_ms']
        f.helper.ok(f, 'PostToolUse')
        self.assertEqual(self.facts(f)['written_ms'], first)       # within 2 seconds: not rewritten
        path = f.db.parent / 'runtime' / 'watch-facts.json'
        path.unlink()
        path.mkdir()                                               # an odd file: the hook still answers
        out = f.helper.ok(f, 'UserPromptSubmit', prompt='fixture prompt')
        self.assertTrue(out['operation_result']['ok'])
        self.assertTrue(path.is_dir())


if __name__ == '__main__':
    unittest.main()
