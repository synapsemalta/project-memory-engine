# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.0 Phase 2: automatic bookmarks, tidy-up, phantom chats and recovery limits."""
import contextlib
import json
import os
import sqlite3
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from test_v620_m1 import M1Fixture
import test_v620_m2_capture as capture_cases
import test_v650_auto_binding as binding_cases
import test_v650_consolidation_completion as completion_cases
import test_v650_watch_state as watch_state


def borrow(source):
    """Copy a fixture class's helpers without inheriting its tests."""
    return {name: fn for name, fn in vars(source).items() if callable(fn) and not name.startswith('test_')}


class AskWhilePending(M1Fixture):
    locals().update(borrow(watch_state.S3WatchTests))

    def test_bookmark_is_asked_for_while_input_is_pending_and_saved_after_capture(self):
        f, b = self.setup_scheduler()
        b.observe(f)
        capture_cases.CaptureTests().observe(f)          # a new message arrives and stays pending
        b.sample(f, 70000)
        _, data = b.observe(f)
        self.assertTrue(data['checkpoint_due'], data)
        self.assertIn('Input is pending', data['message'])
        created = data['request_created']
        early = f.core.execute('checkpoint_task', b.checkpoint(f, created))
        self.assertFalse(early['ok']); self.assertEqual(early['error']['code'], 'REQUEST_CAPTURE_PENDING')
        capture = capture_cases.CaptureTests()
        out = f.core.execute('request_capture', capture.capture_request(f, mode='no_request_change'))
        self.assertTrue(out['ok'], out)
        saved = f.core.execute('checkpoint_task', b.checkpoint(f, created))
        if not saved['ok'] and saved['error']['code'] in ('CONTEXT_REQUIRED', 'RECOVERY_REQUIRED'):
            f.m1_helper.ready(f); saved = f.core.execute('checkpoint_task', b.checkpoint(f, created))
        self.assertTrue(saved['ok'], saved)
        self.assertEqual(saved['data']['checkpoint_request_id'], created['request_id'])
        _, after = b.observe(f, tool='memory_checkpoint_task')
        self.assertEqual(after['last_verified']['checkpoint_id'], saved['data']['checkpoint_id'])
        rows = self.query(f, 'SELECT state FROM pm65_checkpoint_requests', plane='continuity')
        self.assertEqual(rows, [{'state': 'verified'}])

    def test_a_different_request_still_overtakes_an_open_bookmark_request(self):
        f, b = self.setup_scheduler()
        created = self.due(f, b)
        capture_cases.CaptureTests().observe(f)
        capture = capture_cases.CaptureTests()
        out = f.core.execute('request_capture', capture.capture_request(
            f, mode='replace', rid=f.active_request_id, body=capture.body(f), select_new=True))   # a different request is selected
        self.assertTrue(out['ok'], out)
        b.observe(f)
        rows = self.query(f, 'SELECT request_id,state FROM pm65_checkpoint_requests', plane='continuity')
        self.assertIn({'request_id': created['request_id'], 'state': 'overtaken'}, rows)


class ParkedNotes(M1Fixture):
    locals().update(borrow(completion_cases.ConsolidationCompletionTests))

    def age_notes(self, f, days):
        """Test-only time travel: make every saved note look `days` older."""
        old = datetime.fromtimestamp(time.time() - days * 86400, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        with contextlib.closing(sqlite3.connect(str(f.memory / 'runtime/continuity.sqlite'))) as conn:
            conn.create_function('pm_write_authorized', 0, lambda: 1)
            conn.create_function('pm_maintenance_authorized', 0, lambda: 1)
            conn.create_function('pm_writer_api_version', 0, lambda: 2)
            conn.execute('UPDATE checkpoints SET created_ts=?', (old,))
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pm65_consolidation_items'").fetchone():
                conn.execute('UPDATE pm65_consolidation_items SET created_ms=created_ms-?', (days * 86400000,))
            conn.commit()

    def test_job_end_asks_for_a_tidy_up_then_old_notes_are_parked(self):
        f = self.source_done()
        out = f.core.execute('request_complete', self.complete(f))
        self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'CONSOLIDATION_DECISION_REQUIRED')
        self.assertIn('still wait', out['error']['message'])
        self.assertIn('memory_consolidation_queue', out['error']['message'])
        self.age_notes(f, 8)
        done = f.core.execute('request_complete', self.complete(f, consolidation='done'))
        self.assertTrue(done['ok'], done)
        row = self.query(f, 'SELECT result_json FROM pm_commits WHERE receipt_id=?', (done['receipt_id'],))[0]
        observed = json.loads(row['result_json'])['consolidation']
        self.assertEqual(observed['choice'], 'done'); self.assertEqual(observed['pending_items'], 0)
        self.assertEqual(observed['dispositions'], {'parked': 1})
        self.assertTrue(observed['items_preserved']); self.assertFalse(observed['working_store_modified'])

    def test_recent_notes_are_not_parked(self):
        f = self.source_done()
        self.age_notes(f, 6)
        out = f.core.execute('request_complete', self.complete(f, consolidation='done'))
        self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'CONSOLIDATION_INCOMPLETE')

    def test_parking_can_be_switched_off(self):
        # Policy has to be in config.yaml before the source context is prepared (the
        # context pins the config), so ride along with the fixture's own config lines.
        original = self.fresh
        self.fresh = lambda count=1: original(count, max_items_per_pass='10\n  consolidation_park_after_days: 0')
        try:
            f = self.source_done()
        finally:
            del self.fresh
        self.assertIn('consolidation_park_after_days: 0', (f.memory / 'config.yaml').read_text(encoding='utf-8'))
        self.age_notes(f, 30)
        out = f.core.execute('request_complete', self.complete(f, consolidation='done'))
        self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'CONSOLIDATION_INCOMPLETE')


def authorized(path):
    """Test-only direct write to a disposable fixture store (guards satisfied)."""
    conn = sqlite3.connect(str(path))
    conn.create_function('pm_write_authorized', 0, lambda: 1)
    conn.create_function('pm_maintenance_authorized', 0, lambda: 1)
    conn.create_function('pm_writer_api_version', 0, lambda: 2)
    return contextlib.closing(conn)


class PhantomChats(M1Fixture):
    locals().update(borrow(binding_cases.AutomaticBindingTests))

    def missing_log(self, f):
        return str(f.memory.parent / 'codex-sessions' / 'rollout-never-written.jsonl')

    def test_codex_chat_without_a_chat_log_gets_no_task_notice_or_text(self):
        # 6.6.7 (F6): Codex helper chats name no chat log at all (36 of 36 in two real projects).
        f = self.fresh(); before = self.sqlstate(f)
        out = self.command(f, transcript_path=None)
        self.assertIsNone(out['message'], out)
        self.assertEqual(out['automatic_binding']['mode'], 'skipped_no_chat_log')
        self.assertEqual(self.query(f, 'SELECT task_run_id FROM pm_task_runs'), [])
        self.assertEqual(self.query(f, 'SELECT event_id FROM pm_input_events'), [])
        self.assertEqual(before, self.sqlstate(f), 'nothing at all is written for a chat with no chat log')

    def test_a_chat_whose_log_exists_is_bound_as_before(self):
        f = self.fresh()
        log = f.memory.parent / 'rollout-real.jsonl'; log.write_text('{}\n', encoding='utf-8')
        out = self.command(f, transcript_path=str(log))
        self.assertTrue(out['automatic_binding']['created'], out)
        self.assertEqual(len(self.query(f, 'SELECT task_run_id FROM pm_task_runs')), 1)
        self.assertIn('CAPTURE REQUIRED', out['message'])

    def test_a_log_not_written_yet_is_bound_and_switching_off_binds_without_one(self):
        # 6.6.7 (F6): a real chat names its log, sometimes before Codex writes it.
        f = self.fresh()
        self.assertTrue(self.command(f, transcript_path=self.missing_log(f))['automatic_binding']['created'])
        g = self.fresh()
        with (g.memory / 'config.yaml').open('a') as stream:
            stream.write('  automatic_binding_requires_transcript: false\n')
        self.assertTrue(self.command(g, transcript_path=None)['automatic_binding']['created'])

    def age(self, f, hours):
        with authorized(f.db) as conn:
            shift = hours * 3600000
            conn.execute('UPDATE pm_task_runs SET updated_at_ms=updated_at_ms-?, created_at_ms=created_at_ms-?', (shift, shift))
            conn.execute('UPDATE pm_commits SET committed_at_ms=committed_at_ms-?', (shift,))
            conn.commit()

    def close(self, f, hours=24):
        from memory_v65_auto_bind import close_idle
        meta = self.meta(f)
        f.core.deadline = time.monotonic() + 30
        request = {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch'],
                   'host_session_key': 'codex:someone-else', 'agent_id': 'root'}
        return close_idle(f.core, f.module, request, hours)

    def test_idle_empty_shell_is_closed_and_its_stuck_jobs_retired(self):
        f = self.fresh(); shell = self.command(f)['task_run_id']
        stuck = self.query(f, "SELECT j.job_id FROM pm_jobs j JOIN pm_commits c ON c.receipt_id=j.receipt_id "
                              "WHERE c.task_run_id=? AND j.state IN ('queued','retry_wait')", (shell,))
        self.assertTrue(stuck)
        self.assertIsNone(self.close(f), 'a fresh shell is not idle yet')
        self.age(f, 25)
        closed = self.close(f)
        self.assertEqual(closed['closed_task_run_ids'], [shell]); self.assertEqual(closed['retired_jobs'], len(stuck))
        self.assertEqual(self.query(f, 'SELECT status FROM pm_task_runs WHERE task_run_id=?', (shell,)), [{'status': 'closed'}])
        states = {r['state'] for r in self.query(f, 'SELECT j.state FROM pm_jobs j JOIN pm_commits c ON c.receipt_id=j.receipt_id WHERE c.task_run_id=?', (shell,))}
        self.assertNotIn('queued', states); self.assertIn('obsolete', states)
        receipt = self.query(f, "SELECT task_run_id,result_json FROM pm_commits WHERE operation_type='maintenance'")
        self.assertEqual(len(receipt), 1); self.assertIsNone(receipt[0]['task_run_id'])
        self.assertEqual(json.loads(receipt[0]['result_json'])['data']['closed_task_run_ids'], [shell])
        self.assertIsNone(self.close(f), 'nothing left to close')

    def test_a_returning_chat_gets_a_fresh_shell(self):
        f = self.fresh(); old = self.command(f)['task_run_id']
        self.age(f, 25); self.close(f)
        out = self.command(f, message='message-two')
        self.assertTrue(out['automatic_binding']['created'], out)
        self.assertEqual(out['automatic_binding']['reopened_after_idle'], old)
        self.assertNotEqual(out['task_run_id'], old)
        self.assertEqual(out['hook_binding_revision'], 2)
        runs = {r['task_run_id']: r['status'] for r in self.query(f, 'SELECT task_run_id,status FROM pm_task_runs')}
        self.assertEqual(runs, {old: 'closed', out['task_run_id']: 'active'})
        again = self.command(f, message='message-three')
        self.assertEqual(again['task_run_id'], out['task_run_id']); self.assertFalse(again['automatic_binding']['created'])

    def test_shells_with_captured_work_or_other_owners_activity_are_kept(self):
        f = self.fresh(); a = self.command(f)
        self.capture_actual_fixture(f, a)                        # chat-a captured real work
        b = self.command(f, chat='chat-b', message='message-b')  # chat-b is an untouched shell
        self.age(f, 25)
        closed = self.close(f)
        self.assertEqual(closed['closed_task_run_ids'], [b['task_run_id']])
        self.assertEqual(self.query(f, 'SELECT status FROM pm_task_runs WHERE task_run_id=?', (a['task_run_id'],)), [{'status': 'active'}])

    def test_switched_off_closes_nothing(self):
        f = self.fresh(); self.command(f); self.age(f, 1000)
        self.assertIsNone(self.close(f, hours=0))

    def test_housekeeping_runs_the_idle_sweep_after_a_saving_call(self):
        f = self.fresh(); shell = self.command(f)['task_run_id']; other = self.command(f, chat='chat-b', message='message-b')
        self.age(f, 25)
        foundation = f.module.load_module('pm62_foundation_phase2', 'memory_v62.py').Foundation(f.core, vars(f.module))
        meta = self.meta(f)
        request = {'project_id': meta['pm_project_id'], 'store_epoch': meta['pm_store_epoch'], 'host_session_key': 'codex:chat-b',
                   'agent_id': 'root', 'task_run_id': other['task_run_id'], 'context_generation': 0}
        with mock.patch.dict(os.environ, {'PROJECT_MEMORY_HOUSEKEEPING': '1', 'PROJECT_MEMORY_HOOK_PROCESS': ''}):
            foundation._housekeeping('commit_memory', request, {'ok': True, 'commit_state': 'committed', 'durable_committed': True})
        closed = {r['task_run_id'] for r in self.query(f, "SELECT task_run_id FROM pm_task_runs WHERE status='closed'")}
        self.assertEqual(closed, {shell}, 'the calling chat never closes its own run')


import test_v650_recovery_finish as finish_cases
import test_v650_recovery_guard as guard_cases


class StalledRecovery(M1Fixture):
    locals().update(borrow(finish_cases.RecoveryFinishTests))

    def age_recovery(self, f, hours):
        """Test-only time travel for the open recovery (ledger, reads, episode)."""
        shift = hours * 3600000
        def older(ep):
            for k in ('confirmed_ms', 'updated_ms', 'first_signal_ms'):
                if type(ep.get(k)) is int: ep[k] -= shift
            return ep
        dump = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        with authorized(f.memory / 'runtime/continuity.sqlite') as conn:
            conn.execute('UPDATE pm65_recovery_ledger SET created_ms=created_ms-?, updated_ms=updated_ms-?', (shift, shift))
            conn.execute('UPDATE pm65_recovery_deliveries SET created_ms=created_ms-?, updated_ms=updated_ms-?', (shift, shift))
            for episode_id, raw in conn.execute('SELECT episode_id, episode_json FROM pm65_compaction_episodes').fetchall():
                conn.execute('UPDATE pm65_compaction_episodes SET episode_json=? WHERE episode_id=?', (dump(older(json.loads(raw))), episode_id))
            for key, raw in conn.execute('SELECT watch_key, state_json FROM pm65_watch').fetchall():
                state = json.loads(raw); latest = (state.get('episode_cursor') or {}).get('latest_episode')
                if latest: older(latest)
                conn.execute('UPDATE pm65_watch SET state_json=? WHERE watch_key=?', (dump(state), key))
            conn.commit()

    def health(self, f, **extra):
        request = guard_cases.RecoveryReadGuardTests.base(self, f, **extra)
        return f.core.execute('health_status', request)

    def charged(self, f):
        rows = self.query(f, 'SELECT charged_bytes FROM pm65_recovery_ledger', plane='continuity')
        return rows[0]['charged_bytes'] if rows else 0

    def test_a_stalled_recovery_times_out_and_bookmarks_resume(self):
        f = self.fresh(); self.assertTrue(self.watch(f)['recovery_due'])
        card = f.lifecycle.ok(f, 'PostToolUse', 'card-delivered')     # the card opens the ledger
        self.assertIn('PROJECT MEMORY RECOVERY', card['message']); self.assertEqual(self.ledger(f)['state'], 'open')
        self.age_recovery(f, 3)
        out = f.lifecycle.ok(f, 'PostToolUse', 'three-hours-later')
        self.assertNotIn('RECOVERY REQUIRED', out['message'] or '')
        state = self.watch(f)
        self.assertFalse(state['recovery_due']); self.assertFalse(state['episode_cursor']['recovery_due'])
        self.assertEqual(state['recovery_timed_out']['episode_id'], f.episode)
        self.assertEqual(state['episode_cursor']['latest_episode']['state'], 'not_completed')
        ledger = self.ledger(f); self.assertEqual(ledger['state'], 'ended')
        self.assertEqual(json.loads(ledger['close_evidence_json'])['reason'], 'stalled_recovery_timed_out')
        # Nothing is marked recovered: the next memory write still needs a fresh baseline.
        task = self.query(f, 'SELECT baseline_required FROM pm_task_runs WHERE task_run_id=?', (f.identity['task_run_id'],))[0]
        self.assertEqual(task['baseline_required'], 1)
        health = self.health(f); self.assertTrue(health['ok'], health)
        stalled = [x['stalled_recovery'] for x in health['data']['recovery_controls'] if x['stalled_recovery']]
        self.assertEqual(stalled[0]['episode_id'], f.episode)
        self.assertTrue(self.prepare(f)['ok'], 'a complete preparation still works after the timeout')

    def test_a_recent_recovery_stays_open(self):
        f = self.fresh(); self.age_recovery(f, 1)
        out = f.lifecycle.ok(f, 'PostToolUse', 'one-hour-later')
        self.assertIn('PROJECT MEMORY RECOVERY', out['message']); self.assertTrue(self.watch(f)['recovery_due'])

    def test_timeout_can_be_switched_off(self):
        f = self.fresh()
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('  stalled_recovery_timeout_minutes: 0\n')
        self.age_recovery(f, 48)
        f.lifecycle.ok(f, 'PostToolUse', 'two-days-later')
        self.assertTrue(self.watch(f)['recovery_due'])

    def test_status_reads_during_recovery_cannot_spend_the_allowance(self):
        f = self.fresh(); before = self.charged(f)
        out = self.health(f)
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'RECOVERY_BUDGET_EXCEEDED')
        self.assertIn('Status reads are limited to 4096 bytes', out['error']['message'])
        size = len(f.module.canonical(out).encode()); self.assertLessEqual(size, 2048)
        self.assertEqual(self.charged(f), before + size + 600)
        self.assertTrue(self.prepare(f)['ok'], 'the memory baseline still fits afterwards')

    def test_native_mcp_status_read_during_recovery_gets_the_capped_refusal_in_one_charge(self):
        import asyncio
        from contextvars import ContextVar
        from types import SimpleNamespace
        f = self.fresh(); server, registered = f.package_helper.server_tools(f, True)
        native = ContextVar('pm660-capped-status'); token = native.set(SimpleNamespace(
            meta={'x-codex-turn-metadata': {'thread_id': 'm1-fixture-chat', 'turn_id': 'fixture-turn'}}, session=object()))
        self.addCleanup(native.reset, token)
        with mock.patch('mcp.server.lowlevel.server.request_ctx', native):
            result = asyncio.run(registered['memory_health_status'](guard_cases.RecoveryReadGuardTests.base(self, f), str(f.root)))
        text = result.content[0].text; body = json.loads(text)
        self.assertFalse(body['ok'], body); self.assertEqual(body['error']['retry_action'], 'finish_recovery_then_read_status')
        self.assertEqual(self.charged(f), len(text.encode()) + 600)
        self.assertEqual(self.query(f, 'SELECT operation FROM pm65_recovery_deliveries', plane='continuity'), [{'operation': 'health_status'}])

    def test_the_status_cap_is_configurable(self):
        f = self.fresh()
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('  status_read_max_bytes_during_recovery: 65536\n')
        out = self.health(f)
        self.assertTrue(out['ok'], out)
        self.assertGreater(len(f.module.canonical(out).encode()), 4096, 'the fixture health read is larger than the default cap')


if __name__ == '__main__':
    unittest.main()
