# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F62) through the guarded stores (S3 fixture). Synthetic host input only."""
import json
import uuid

from test_v620_m1 import M1Fixture
import test_v620_m2_capture as capture_cases
import test_v650_watch_state as state_cases  # puts the engine scripts on sys.path
from memory_v65_adapter_codex import normalise_hook

PROMPT = 'Decision: we decided to keep SQLite in WAL mode. This is important, remember this.'


class PriorityIntegrationTests(M1Fixture):
    def setup(self, enabled=True):
        helper = state_cases.S3WatchTests()
        self.addCleanup(helper.doCleanups)
        f, b = helper.setup_scheduler()
        if not enabled:
            with (f.memory/'config.yaml').open('a') as stream:
                stream.write('  priority_checkpoint_enabled: false\n')
        return f, b, helper

    def watch(self, f):
        return json.loads(self.query(f, 'SELECT state_json FROM pm65_watch', plane='continuity')[0]['state_json'])

    def saved_and_verified(self, f, b, created):
        saved = f.core.execute('checkpoint_task', b.checkpoint(f, created))
        self.assertTrue(saved['ok'], saved)
        _, data = b.observe(f, tool='memory_checkpoint_task')
        self.assertEqual(data['last_verified']['checkpoint_id'], saved['data']['checkpoint_id'])
        return saved

    def prompt(self, f, b, text=PROMPT, turn='turn-b'):
        request = b.hook_request(f)
        event = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'm1-fixture-chat', 'turn_id': turn,
                 'transcript_path': str(f.transcript), 'prompt': text}
        request.update(event_name='UserPromptSubmit', event_id='prompt-' + str(uuid.uuid4()),
                       v65_event=normalise_hook(event))
        out = f.core.execute('hook_event', request)
        self.assertTrue(out['ok'], out)
        return out['data']

    def capture(self, f):
        cases = capture_cases.CaptureTests()
        out = f.core.execute('request_capture', cases.capture_request(f, mode='no_request_change'))
        self.assertTrue(out['ok'], out)

    def test_important_prompt_right_after_a_save_gets_its_own_checkpoint(self):
        f, b, helper = self.setup()
        self.saved_and_verified(f, b, helper.due(f, b))
        self.prompt(f, b)
        marker = self.watch(f)['priority_checkpoint']
        self.assertEqual(marker['state'], 'pending')
        self.assertEqual(marker['cue'], 'explicit')
        self.assertEqual(set(marker), {'marker_id', 'cue', 'turn_id', 'input_revision', 'context_generation',
                                       'marked_ms', 'state'})
        self.assertNotIn('SQLite in WAL', json.dumps(self.sqlstate(f)))
        self.assertNotIn('remember this', json.dumps(self.sqlstate(f)))
        self.capture(f)
        _, data = b.observe(f, tool='mcp__project_memory__memory_request_capture')
        self.assertTrue(data['checkpoint_due'], data)
        self.assertEqual(data['trigger_reason'], 'priority_cue')
        self.assertIn('Priority:', data['message'])
        self.assertLessEqual(len(data['message'].encode()), 2000)
        self.assertEqual(self.watch(f)['priority_checkpoint']['state'], 'requested')
        self.saved_and_verified(f, b, data['request_created'])
        self.assertEqual(self.watch(f)['priority_checkpoint']['state'], 'verified')
        # A second important message straight after is not held back by the cooldown either.
        self.prompt(f, b, 'Change of plan: from now on keep the backups for 30 days.', turn='turn-c')
        self.assertEqual(self.watch(f)['priority_checkpoint']['cue'], 'steer')
        self.capture(f)
        _, data = b.observe(f, tool='mcp__project_memory__memory_request_capture')
        self.assertTrue(data['checkpoint_due'], data)
        states = [r['state'] for r in self.query(f, 'SELECT state FROM pm65_checkpoint_requests ORDER BY created_ms',
                                                 plane='continuity')]
        self.assertEqual(states, ['verified', 'verified', 'delivered'])

    def test_switched_off_or_plain_prompt_keeps_6_6_7_behaviour(self):
        for enabled, text in ((False, PROMPT), (True, 'Please rename the button to Save.')):
            with self.subTest(enabled=enabled, text=text):
                f, b, helper = self.setup(enabled)
                self.saved_and_verified(f, b, helper.due(f, b))
                self.prompt(f, b, text)
                self.assertNotIn('priority_checkpoint', self.watch(f))
                self.capture(f)
                _, data = b.observe(f, tool='mcp__project_memory__memory_request_capture')
                self.assertFalse(data['checkpoint_due'], data)

    def test_marked_request_overtaken_by_a_newly_selected_request_is_asked_again(self):
        f, b, helper = self.setup()
        self.saved_and_verified(f, b, helper.due(f, b))
        self.prompt(f, b, 'Decision: we decided to start a separate invoice batch.')
        _, first = b.observe(f, tool='Read')  # input still pending: asked against the old request
        self.assertTrue(first['checkpoint_due'], first)
        self.assertIn('Input is pending', first['message'])
        cases = capture_cases.CaptureTests()
        body = cases.body(f, workflow='invoice-batch-2026-10-21')
        out = f.core.execute('request_capture', cases.capture_request(f, mode='additional', body=body, select_new=True))
        self.assertTrue(out['ok'], out)
        _, second = b.observe(f, tool='mcp__project_memory__memory_request_capture')
        self.assertEqual(second['transition'], 'overtaken', second)
        self.assertTrue(second['checkpoint_due'], second)
        self.assertEqual(second['trigger_reason'], 'priority_cue')
        self.assertNotEqual(second['request_created']['request_id'], first['request_created']['request_id'])
        self.assertIn(body['active_request_id'], second['message'])
        f.active_request_id = body['active_request_id']  # the fixture's save helper follows the selection
        self.saved_and_verified(f, b, second['request_created'])
        self.assertEqual(self.watch(f)['priority_checkpoint']['state'], 'verified')

    def stop(self, f, b, turn, active=False):
        request = b.hook_request(f)
        event = {'hook_event_name': 'Stop', 'session_id': 'm1-fixture-chat', 'turn_id': turn,
                 'transcript_path': str(f.transcript), 'stop_hook_active': active}
        request.update(event_name='Stop', event_id='stop-' + str(uuid.uuid4()), v65_event=normalise_hook(event))
        out = f.core.execute('hook_event', request)
        self.assertTrue(out['ok'], out)
        return out['data']

    def test_codex_answer_only_turn_ends_in_one_bounded_continuation(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                f, b, helper = self.setup(enabled)
                self.saved_and_verified(f, b, helper.due(f, b))
                self.prompt(f, b, 'Milestone: phase 2 is done.', turn='turn-q')
                first = self.stop(f, b, 'turn-q')
                self.assertIs(first['continue_turn'], enabled, first)
                if enabled:
                    self.assertEqual(first['trigger_reason'], 'priority_cue')
                    self.assertIn('Capture, save, verify, then stop', first['message'])
                    self.assertFalse(self.stop(f, b, 'turn-q', active=True)['continue_turn'])
                    self.assertFalse(self.stop(f, b, 'turn-q')['continue_turn'])

    def test_a_save_made_before_the_important_input_never_settles_its_marker(self):
        f, b, helper = self.setup()
        created = helper.due(f, b)
        saved = f.core.execute('checkpoint_task', b.checkpoint(f, created))
        self.assertTrue(saved['ok'], saved)
        # The readback happens only at the next hook, after the important prompt arrived.
        self.prompt(f, b)
        self.capture(f)
        _, data = b.observe(f, tool='mcp__project_memory__memory_request_capture')
        self.assertEqual(data['last_verified']['checkpoint_id'], saved['data']['checkpoint_id'])
        self.assertNotEqual(self.watch(f)['priority_checkpoint']['state'], 'verified')
        _, data = b.observe(f, tool='Bash')
        self.assertTrue(data['checkpoint_due'], data)
        self.assertEqual(data['trigger_reason'], 'priority_cue')

    def test_marked_message_in_a_chat_with_nothing_captured_is_asked_for_capture_first(self):
        # 6.6.8 live test G2 (Claude Code, Sonnet): the agent never captured, so no request
        # existed and the marked message was never asked for.
        f, b, helper = self.setup()
        self.saved_and_verified(f, b, helper.due(f, b))
        self.prompt(f, b, 'Please stop that task.', turn='turn-x')
        cases = capture_cases.CaptureTests()
        out = f.core.execute('request_capture', cases.capture_request(f, mode='cancel', rid=f.active_request_id))
        self.assertTrue(out['ok'], out)
        said = self.prompt(f, b, turn='turn-b')
        self.assertIn('was marked important (explicit)', said['message'])
        _, tool = b.observe(f, tool='Write')
        self.assertTrue(tool['checkpoint_due'], tool)
        self.assertIsNone(tool['request_created'])
        self.assertIn('PROJECT MEMORY CAPTURE NEEDED', tool['message'])
        self.assertNotIn('Capture, save, verify, then stop', tool['message'])
        self.assertLessEqual(len(tool['message'].encode()), 1200)
        marker = self.watch(f)['priority_checkpoint']
        self.assertEqual((marker['state'], marker['nudges']), ('pending', 1))
        stop = self.stop(f, b, 'turn-b')
        self.assertTrue(stop['continue_turn'], stop)
        self.assertIn('Capture, save, verify, then stop', stop['message'])
        _, quiet = b.observe(f, tool='Read')
        self.assertNotIn('CAPTURE NEEDED', quiet.get('message') or '')
        body = cases.body(f, workflow='maple-2026-10-21')
        out = f.core.execute('request_capture', cases.capture_request(f, mode='new', body=body))
        self.assertTrue(out['ok'], out)
        f.active_request_id = body['active_request_id']
        _, asked = b.observe(f, tool='mcp__project_memory__memory_request_capture')
        self.assertTrue(asked['checkpoint_due'], asked)
        self.assertEqual(asked['trigger_reason'], 'priority_cue')
        self.assertIn('Priority:', asked['message'])
        self.saved_and_verified(f, b, asked['request_created'])
        self.assertEqual(self.watch(f)['priority_checkpoint']['state'], 'verified')

    def test_ordinary_work_in_a_chat_with_nothing_captured_is_still_saved(self):
        # 6.7.0 live test G3 (Claude Code, Sonnet medium): the agent never captured, so no
        # checkpoint request could exist and ordinary work was never saved. Markers are off
        # here, so only the ordinary growth path is exercised.
        f, b, helper = self.setup(enabled=False)
        self.prompt(f, b, 'Please stop that task.', turn='turn-x')
        cases = capture_cases.CaptureTests()
        out = f.core.execute('request_capture', cases.capture_request(f, mode='cancel', rid=f.active_request_id))
        self.assertTrue(out['ok'], out)
        self.prompt(f, b, 'Create five files, one at a time.', turn='turn-b')
        b.observe(f, tool='Write')
        b.sample(f, 70000)
        _, tool = b.observe(f, tool='Write')
        self.assertTrue(tool['checkpoint_due'], tool)
        self.assertIsNone(tool['request_created'])
        self.assertIn('PROJECT MEMORY CAPTURE NEEDED', tool['message'])
        self.assertIn('unsaved work', tool['message'])
        self.assertNotIn('marked important', tool['message'])
        self.assertLessEqual(len(tool['message'].encode()), 1200)
        self.assertNotIn('priority_checkpoint', self.watch(f))
        body = cases.body(f, workflow='five-files-2026-10-21')
        out = f.core.execute('request_capture', cases.capture_request(f, mode='new', body=body))
        self.assertTrue(out['ok'], out)
        f.active_request_id = body['active_request_id']
        _, asked = b.observe(f, tool='mcp__project_memory__memory_request_capture')
        self.assertTrue(asked['checkpoint_due'], asked)
        self.assertIn('PROJECT MEMORY CHECKPOINT REQUEST', asked['message'])
        self.saved_and_verified(f, b, asked['request_created'])
        _, after = b.observe(f, tool='Write')
        self.assertFalse(after['checkpoint_due'], after)

    def test_a_prompt_after_a_turn_stopped_before_any_tool_event_is_marked(self):
        # 6.6.8 live test G1: stop button during the first tool call, then a redirect.
        f, b, helper = self.setup()
        self.saved_and_verified(f, b, helper.due(f, b))
        self.stop(f, b, 'turn-a')
        self.prompt(f, b, 'What is 2+2?', turn='turn-q')
        self.stop(f, b, 'turn-q')                      # an answered turn ends with its Stop
        self.prompt(f, b, 'Run the command sleep 60.', turn='turn-s')
        self.assertNotIn('priority_checkpoint', self.watch(f))
        said = self.prompt(f, b, 'Never mind. Create b.txt instead.', turn='turn-r')
        self.assertEqual(self.watch(f)['priority_checkpoint']['cue'], 'mid_turn')
        self.assertIn('was marked important (mid turn)', said['message'])
