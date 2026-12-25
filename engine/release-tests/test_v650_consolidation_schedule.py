# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Active-turn offers in disposable stores with synthetic SDK/command identity.

These are engine and subprocess fixtures, never native host qualification.
"""
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
import uuid
from unittest import mock
from test_v620_m1 import M1Fixture, SCRIPTS
import test_v650_watch as watches
import test_v650_consolidation_queue as queues
import test_v650_consolidation_ledger as ledgers
import test_v621_native_binding as bindings
import test_routine_save_641 as routine
import test_v620_m2_capture as captures
import test_v620_m2_actions as actions
from memory_v65_capabilities import CommandHookObservation


class ConsolidationScheduleTests(M1Fixture):
    def fresh(self, *, native_capture=True):
        w = watches.WatchTests(); self.addCleanup(w.doCleanups)
        f = w.ready_watch(); f.watch = w
        with (f.memory/'config.yaml').open('a') as stream:
            stream.write('  v65_scheduler_enabled: true\n  v65_consolidation_enabled: true\n')
        f.routine = routine.RoutineSaveTests(); self.addCleanup(f.routine.doCleanups)
        f.queue = queues.ConsolidationQueueTests(); self.addCleanup(f.queue.doCleanups)
        f.turn = 'synthetic-schedule-turn'
        if native_capture:
            f.routine.native(f, turn=f.turn)
            self.prepare(f)
        else:
            f.m1_helper.ready(f)
        return f

    def prepare(self, f):
        f.routine.native(f, turn=f.turn, capture=False)
        extra = {'task_fence': f.fence} if hasattr(f, 'fence') else {}
        out = f.core.execute('prepare_context', f.m1_helper.prepare_request(f, input_mode='current_request', **extra))
        self.assertTrue(out['ok'], out)
        self.assertTrue(out['data']['current_request_bound'])
        self.assertFalse(out['data']['current_input_confirmed'])
        return out

    def post(self, f, *, command=True, turn=None, name='PostToolUse', tool='Bash', **changes):
        req = f.watch.hook_request(f, tool=tool)
        req.update(event_name=name, context_generation=f.identity['context_generation'])
        if hasattr(f, 'fence'): req['task_fence'] = f.fence
        req['v65_event'].update(event=name, turn_id=turn or f.turn, **changes)
        if command:
            f.core.pm65_command_observation = CommandHookObservation(
                f.identity2['host_session_key'], 'root', name, req['event_id'])
        try:
            out = f.core.execute('hook_event', req)
        finally:
            f.core.__dict__.pop('pm65_command_observation', None)
        self.assertTrue(out['ok'], out)
        return req, out['data']

    def save(self, f, **changes):
        req = f.m1_helper.checkpoint_request(f, **changes)
        out = f.core.execute('checkpoint_task', req)
        self.assertTrue(out['ok'], out)
        return out

    def staged(self, f, count=3):
        saved = []
        for _ in range(count):
            saved.append(self.save(f))
            self.post(f, command=False, tool='memory_checkpoint_task')
        return saved

    def state(self, f):
        return json.loads(self.query(f, 'SELECT state_json FROM pm65_watch', plane='continuity')[0]['state_json'])

    def write_fixture(self, f, sql, args=(), *, working=True):
        # Negative-state injection is restricted to these disposable test stores.
        path = f.core.cdb if working else f.db
        with contextlib.closing(sqlite3.connect(path)) as conn:
            conn.create_function('pm_writer_api_version', 0, lambda: 2)
            conn.create_function('pm_write_authorized', 0, lambda: 1)
            conn.create_function('pm_maintenance_authorized', 0, lambda: 1)
            conn.execute(sql, args); conn.commit()

    def test_three_readback_checkpoints_offer_without_source_or_semantic_writes(self):
        f = self.fresh(); self.staged(f, 2)
        _, below = self.post(f)
        self.assertEqual(below['consolidation_schedule']['reason'], 'below_trigger')
        self.save(f); durable = self.sqlstate(f)['durable']
        _, out = self.post(f, tool='memory_checkpoint_task')
        offer = out['consolidation_schedule']
        self.assertTrue(offer['offered'], out)
        self.assertEqual(offer['trigger_reason'], 'three_verified_checkpoints')
        self.assertEqual(offer['verified_pending_checkpoints_lower_bound'], 3)
        self.assertLessEqual(len(out['message'].encode()), 2000)
        self.assertIn('Same working AI', out['message'])
        self.assertFalse(out['continue_turn']); self.assertFalse(out['checkpoint_due'])
        self.assertFalse(out['mutation_ready']); self.assertFalse(out['native_host_qualified'])
        self.assertFalse(offer['model_visible_delivery_verified'])
        self.assertEqual(durable, self.sqlstate(f)['durable'])
        self.assertEqual(self.query(f, 'SELECT * FROM pm65_consolidation_passes', plane='continuity'), [])
        self.assertEqual(self.query(f, 'SELECT * FROM pm65_consolidation_decisions', plane='continuity'), [])

    def test_unverified_history_does_not_count_as_three_verified_checkpoints(self):
        f = self.fresh()
        for _ in range(3): self.save(f)
        _, out = self.post(f)
        self.assertEqual(out['consolidation_schedule']['reason'], 'below_trigger')
        self.assertEqual(len(self.query(f, 'SELECT * FROM pm65_consolidation_checkpoints', plane='continuity')), 1)

    def test_portable_hook_and_wrong_or_missing_turn_cannot_supply_native_capture(self):
        f = self.fresh(); self.staged(f)
        _, out = self.post(f, command=False)
        self.assertEqual(out['consolidation_schedule']['reason'], 'native_hook_identity_unavailable')
        _, out = self.post(f, turn='different-turn')
        self.assertEqual(out['consolidation_schedule']['reason'], 'current_turn_capture_required')
        req = f.watch.hook_request(f)
        f.core.pm65_command_observation = CommandHookObservation(f.identity2['host_session_key'], 'root', 'PostToolUse', req['event_id'])
        try: out = f.core.execute('hook_event', req)
        finally: f.core.__dict__.pop('pm65_command_observation', None)
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['consolidation_schedule']['reason'], 'native_hook_identity_unavailable')
        # Hook processes have no SDK context; only the actual saved capture is used.
        f.core.native_request_identity = None
        _, out = self.post(f)
        self.assertTrue(out['consolidation_schedule']['offered'], out)

    def test_pending_prompt_suppresses_offer_without_classifying_or_inventing_capture(self):
        f = self.fresh(); self.staged(f)
        captures.CaptureTests().observe(f)
        durable = self.sqlstate(f)['durable']; _, out = self.post(f)
        self.assertFalse(out['consolidation_schedule']['offered'])
        self.assertEqual(durable, self.sqlstate(f)['durable'])
        self.assertTrue(self.query(f, "SELECT * FROM pm_input_events WHERE state='pending'"))

    def test_duplicate_event_restart_and_memory_calls_do_not_repeat_same_turn_offer(self):
        f = self.fresh(); self.staged(f); req, out = self.post(f)
        self.assertTrue(out['consolidation_schedule']['offered'], out)
        original = self.state(f)['consolidation_last_offer']; before = self.sqlstate(f)
        repeated = f.core.execute('hook_event', req)
        self.assertTrue(repeated['data']['deduplicated_event']); self.assertEqual(before, self.sqlstate(f))
        f.core = type(f.core)(f.core.L, f.core.db, f.core.explicit_direct, allowed_roots=f.core.allowed_roots)
        for tool in ('memory_consolidation_queue', 'memory_consolidation_disposition', 'memory_consolidation_follow_up'):
            _, later = self.post(f, tool=tool)
            self.assertEqual(later['consolidation_schedule']['reason'], 'already_offered_this_turn')
            self.assertIsNone(later['message'])
        self.assertEqual(original, self.state(f)['consolidation_last_offer'])

    def test_new_turn_needs_fresh_capture_and_observes_offer_cooldown(self):
        f = self.fresh(); self.staged(f); self.post(f)
        now = f.core.now(); f.core.clock = lambda: now + 1000
        f.turn = 'synthetic-next-turn'; f.routine.native(f, turn=f.turn); self.prepare(f)
        _, early = self.post(f)
        self.assertEqual(early['consolidation_schedule']['reason'], 'cooldown')
        f.core.clock = lambda: now + 61000
        _, later = self.post(f)
        self.assertTrue(later['consolidation_schedule']['offered'], later)

    def test_current_post_recovery_anchor_can_trigger_before_three_checkpoints(self):
        f = self.fresh(); saved = self.save(f, trigger='post_recovery_anchor')
        _, out = self.post(f)
        self.assertEqual(out['consolidation_schedule']['trigger_reason'], 'post_recovery_anchor', out)
        self.assertEqual(out['consolidation_schedule']['anchor_id'], saved['data']['checkpoint_id'])

    def finish_progress(self, f):
        h = actions.ActionProgressTests(); self.addCleanup(h.doCleanups)
        body = h.current(f)['request']; req = h.plan_req(f); action = req['action']
        action['output_refs'] = list(body['required_outputs'])
        action['condition_refs'] = [x['condition_id'] for x in body['completion_conditions']]
        action['expected']['outputs'].update(catalogue={'captured': True}, **{'draft-batch': {'drafts': 3}})
        req['action_sha256'] = f.module.digest(action)
        out = f.core.execute('request_plan_action', req); self.assertTrue(out['ok'], out)
        proof = []
        for output in action['output_refs']:
            path = f.root/(output+'.json')
            path.write_text(json.dumps({'memory_action': h.metadata(f, req, output), 'content': action['expected']['outputs'][output]}))
            proof.append({'type': 'artifact', 'output_id': output, 'path': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
        progress = h.observe_req(f, action['action_id'], state='verified', evidence=proof, complete=action['output_refs'])
        out = f.core.execute('request_progress', progress); self.assertTrue(out['ok'], out)
        self.prepare(f)

    def test_request_progress_finished_offers_before_request_complete(self):
        f = self.fresh(); self.finish_progress(f); self.save(f)
        _, out = self.post(f, tool='memory_request_progress')
        self.assertEqual(out['consolidation_schedule']['trigger_reason'], 'request_work_finished', out)
        self.assertEqual(f.m1_helper.current(f)['lifecycle'], 'active')

    def test_all_settled_items_do_not_create_feedback_work(self):
        f = self.fresh(); self.staged(f)
        h = ledgers.ConsolidationLedgerTests(); self.addCleanup(h.doCleanups)
        items = h.items(f)
        out = h.decide(f, h.request(f, [h.decision(item) for item in items])); self.assertTrue(out['ok'], out)
        _, out = self.post(f)
        self.assertEqual(out['consolidation_schedule']['reason'], 'no_verified_undecided_items')
        self.assertIsNone(out['message'])

    def test_portable_capture_cannot_substitute_for_current_native_capture(self):
        f = self.fresh(native_capture=False); self.staged(f)
        _, out = self.post(f)
        self.assertEqual(out['consolidation_schedule']['reason'], 'current_turn_capture_required')
        self.assertIsNone(out['message'])

    def test_derived_anchors_do_not_inflate_the_three_checkpoint_trigger(self):
        f = self.fresh(); self.staged(f, 1)
        h = ledgers.ConsolidationLedgerTests(); self.addCleanup(h.doCleanups)
        items = h.items(f)
        for _ in range(3):
            out = f.core.execute('checkpoint_task', h.anchor_request(f, items))
            self.assertTrue(out['ok'], out); self.post(f, command=False)
        _, out = self.post(f)
        self.assertEqual(out['consolidation_schedule']['reason'], 'below_trigger', out)

    def test_old_generation_carried_items_still_trigger_despite_superseded_label(self):
        f = self.fresh(); self.staged(f)
        h = ledgers.ConsolidationLedgerTests(); self.addCleanup(h.doCleanups)
        items = h.items(f)
        reset = f.core.execute('context_reset', f.m1_helper.resume_request(f, operation_id=str(uuid.uuid4()),
            previous_context_generation=0, reason='compaction'))
        self.assertTrue(reset['ok'], reset); f.identity['context_generation'] = 1
        self.prepare(f)
        anchor = f.core.execute('checkpoint_task', h.anchor_request(f, items)); self.assertTrue(anchor['ok'], anchor)
        _, out = self.post(f)
        self.assertEqual(out['consolidation_schedule']['trigger_reason'], 'three_verified_checkpoints', out)
        carried = self.query(f, "SELECT disposition FROM pm65_consolidation_items WHERE category='candidate' AND checkpoint_id!=?",
            (anchor['data']['checkpoint_id'],), plane='continuity')
        self.assertTrue(all(x['disposition'] == 'superseded' for x in carried))

    def test_existing_open_pass_does_not_spawn_a_second_maintenance_offer(self):
        f = self.fresh(); self.staged(f); prepared = self.prepare(f)
        task = f.m1_helper.task(f)
        claim = f.core.execute('task_claim', f.m1_helper.request(f, context_id=prepared['data']['context_id'],
            task_id=task['task_id'], expected_fence=0, lease_seconds=600))
        self.assertTrue(claim['ok'], claim); f.fence = claim['data']['fence']; self.prepare(f)
        h = ledgers.ConsolidationLedgerTests(); self.addCleanup(h.doCleanups)
        refs = h.anchor_request(f, h.items(f))['consolidates']
        begin = f.core.execute('consolidation_begin', f.queue.request(f, operation_id=str(uuid.uuid4()), task_fence=f.fence, origins=refs))
        self.assertTrue(begin['ok'], begin)
        _, out = self.post(f)
        self.assertEqual(out['consolidation_schedule']['reason'], 'pass_already_open', out)
        self.assertIsNone(out['message'])

    def test_corrupt_checkpoint_refuses_offer_without_claiming_a_semantic_decision(self):
        f = self.fresh(); saved = self.staged(f)
        self.write_fixture(f, 'UPDATE checkpoints SET payload_sha256=? WHERE checkpoint_id=?',
                           ('0'*64, saved[0]['data']['checkpoint_id']))
        durable = self.sqlstate(f)['durable']; _, out = self.post(f)
        self.assertEqual(out['consolidation_schedule']['reason'], 'inspection_unavailable', out)
        self.assertIsNone(out['message']); self.assertEqual(durable, self.sqlstate(f)['durable'])
        self.assertEqual(self.query(f, 'SELECT * FROM pm65_consolidation_decisions', plane='continuity'), [])

    def test_changed_policy_at_final_check_does_not_commit_an_offer(self):
        f = self.fresh(); self.staged(f); seen = []
        def disable(name, core, details):
            if name == 'pm65_consolidation_offer_checked':
                seen.append(name); path = f.memory/'config.yaml'
                path.write_text(path.read_text().replace('v65_consolidation_enabled: true', 'v65_consolidation_enabled: false'))
        f.core.fault_hook = disable
        try: _, out = self.post(f)
        finally: f.core.fault_hook = None
        self.assertTrue(seen); self.assertEqual(out['consolidation_schedule']['reason'], 'capture_or_policy_changed')
        self.assertNotIn('consolidation_last_offer', self.state(f)); self.assertIsNone(out['message'])

    def test_stop_and_interrupt_never_start_consolidation(self):
        f = self.fresh(); self.staged(f)
        for name in ('Stop', 'Interrupt'):
            _, out = self.post(f, name=name, stop_hook_active=False)
            self.assertEqual(out['consolidation_schedule']['reason'], 'outside_active_turn')
            self.assertIsNone(out['message'])
        _, out = self.post(f)
        self.assertEqual(out['consolidation_schedule']['reason'], 'continuation_or_interrupted_turn')

    def test_checkpoint_first_and_stop_continuation_stays_save_only(self):
        f = self.fresh(); self.staged(f)
        with mock.patch('memory_v65_watch_scheduler.capabilities', return_value={'meter': 'qualified', 'toolgap_verified': True}):
            # After readback a fresh sample establishes the next growth baseline.
            f.watch.sample(f, 11000); self.post(f, command=False)
            now = f.core.now(); f.core.clock = lambda: now + 61000
            f.watch.sample(f, 71000); _, due = self.post(f)
            self.assertTrue(due['checkpoint_due'], due)
            self.assertEqual(due['consolidation_schedule']['reason'], 'checkpoint_first')
            _, stop = self.post(f, name='Stop', stop_hook_active=False)
            self.assertTrue(stop['continue_turn'], stop)
            req = f.watch.checkpoint(f, due['request_created'])
            saved = f.core.execute('checkpoint_task', req); self.assertTrue(saved['ok'], saved)
            _, after = self.post(f, tool='memory_checkpoint_task')
            self.assertEqual(after['transition'], 'verified')
            self.assertEqual(after['consolidation_schedule']['reason'], 'continuation_or_interrupted_turn')
            self.assertIsNone(after['message'])

    def test_two_command_processes_record_only_one_offer_and_deliver_bounded_context(self):
        f = self.fresh(); self.staged(f)
        _, bound = bindings.BindingTests().bind(f); self.assertTrue(bound['ok'], bound)
        shutil.copytree(SCRIPTS, f.memory/'scripts', dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        processes = []
        for _ in range(2):
            event = {'session_id': 'm1-fixture-chat', 'turn_id': f.turn, 'hook_event_name': 'PostToolUse',
                'cwd': str(f.root), 'tool_name': 'Bash', 'tool_response': 'fixture', 'tool_use_id': 'call-'+str(uuid.uuid4()),
                'transcript_path': str(f.transcript)}
            process = subprocess.Popen([sys.executable, str(f.memory/'scripts/continuity_hook.py'), '--host', 'codex'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=f.root,
                env={**os.environ, 'MEMORY_DIRECT_IO': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'PROJECT_MEMORY_TASK_RUN_ID': ''})
            process.stdin.write(json.dumps(event)); process.stdin.close(); process.stdin = None
            processes.append(process)
        outputs = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, stderr); self.assertEqual(stderr, '')
            if stdout.strip(): outputs.append(json.loads(stdout))
        messages = [x['hookSpecificOutput']['additionalContext'] for x in outputs if x.get('hookSpecificOutput')]
        self.assertEqual(len(messages), 1, outputs)
        self.assertIn('PROJECT MEMORY CONSOLIDATION OFFER', messages[0])
        self.assertLessEqual(len(messages[0].encode()), 2000)
        self.assertFalse(self.state(f)['consolidation_last_offer']['model_visible_delivery_verified'])


if __name__ == '__main__': unittest.main()
