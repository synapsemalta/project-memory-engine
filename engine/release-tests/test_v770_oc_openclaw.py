# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: OpenClaw through Project Memory's own OpenClaw plugin (disposable stores, made-up identities only).

The plugin sends identity and numbers only: an OpenClaw session (".<lifecycle revision>" after /new or /reset), the
workspace, the run of the person's message, a closed importance cue, tool names and ids, sizes and the token counts
OpenClaw reported. The engine records each message as an input notice (a repeated call of the same run is an exact
replay), binds the chat to its task as for Claude Code, feeds the scheduler OpenClaw's own counts, and answers in the
plugin's own shape. OpenClaw's grant covers openclaw: chats only.
"""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest import mock

from test_v620_m1 import SCRIPTS
import test_v650_auto_binding as auto_cases
import memory_v65_adapter_openclaw as adapter
from memory_v65_adapter_base import AdapterUnavailable
import memory_v651_standing_grant as grants

SESSION = '3f1c2b7a-0d4e-4c8b-9a6f-1e2d3c4b5a69'
REVISION = '9b8a7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d'
RUN = '0b1c2d3e-4f50-4617-8293-a4b5c6d7e8f9'
MARK = {'format': 1, 'source': 'project-memory-openclaw', 'plugin_version': '7.7.0'}


def plugin_event(name, cwd='/fixture/garden', session=SESSION, run=RUN, **extra):
    return {'hook_event_name': name, 'session_id': session, 'cwd': cwd, 'openclaw': {**MARK, 'run_id': run}, **extra}


def hook_module():
    spec = importlib.util.spec_from_file_location('pm770_oc_continuity_hook', SCRIPTS / 'continuity_hook.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


class AdapterTests(unittest.TestCase):
    def test_events_become_closed_fields_and_numbers(self):
        out = adapter.normalise_hook(plugin_event('Stop', stop_hook_active=False,
                                                  usage={'used_tokens': 12000, 'window_tokens': 32768, 'model': 'fixture-model'}))
        self.assertEqual(out['host_session_key'], 'openclaw:' + SESSION)
        self.assertEqual((out['turn_id'], out['context_tokens'], out['context_window']), (RUN, 12000, 32768))
        self.assertEqual(out['agent_id'], 'root')
        chat = SESSION + '.' + REVISION
        self.assertEqual(adapter.normalise_hook(plugin_event('UserPromptSubmit', session=chat))['host_session_key'],
                         'openclaw:' + chat)
        tool = adapter.normalise_hook(plugin_event('PostToolUse', tool_name='exec', tool_call_id='call-1',
                                                   tool_response_bytes=420))
        self.assertEqual((tool['tool_name'], tool['tool_use_id'], tool['tool_response_bytes']), ('exec', 'call-1', 420))
        cue = adapter.normalise_hook(plugin_event('UserPromptSubmit', priority_cue='decision'))
        self.assertEqual(cue['priority_cue'], 'decision')

    def test_anything_else_is_refused(self):
        for bad in (plugin_event('Stop'), plugin_event('UserPromptSubmit', session='not-a-session'),
                    plugin_event('Notification'), plugin_event('UserPromptSubmit', priority_cue='mid_turn'),
                    plugin_event('UserPromptSubmit', priority_cue='urgent'), plugin_event('SessionStart', source='compact'),
                    {**plugin_event('UserPromptSubmit'), 'openclaw': {'format': 1, 'source': 'someone-else'}},
                    plugin_event('PostToolUse', tool_name='exec')):
            with self.assertRaises(AdapterUnavailable, msg=str(bad)[:80]):
                adapter.normalise_hook(bad)
        # A window smaller than the count it holds, or below 8,000, is left out; the count stays.
        out = adapter.normalise_hook(plugin_event('Stop', stop_hook_active=False, usage={'used_tokens': 9000, 'window_tokens': 4000}))
        self.assertEqual(out['context_tokens'], 9000); self.assertNotIn('context_window', out)

    def test_the_meter_reads_the_reported_counts_and_repeats_the_last_one_unfresh(self):
        stop = adapter.normalise_hook(plugin_event('Stop', stop_hook_active=False, usage={'used_tokens': 12000, 'window_tokens': 32768}))
        first = adapter.read_meter(stop, None, now_ms=1000)
        self.assertTrue(first['available'] and first['fresh'])
        self.assertEqual(first['sample']['source'], 'openclaw_reported_usage')
        self.assertEqual((first['sample']['used_tokens'], first['sample']['window_tokens'], first['sample']['sequence']), (12000, 32768, 1))
        later = adapter.read_meter({'host': 'openclaw', 'event': 'PostToolUse'}, first['cursor'], now_ms=5000)
        self.assertTrue(later['available']); self.assertFalse(later['fresh'])
        self.assertEqual(later['sample']['sequence'], 1)
        nothing = adapter.read_meter({'host': 'openclaw', 'event': 'UserPromptSubmit'}, None, now_ms=5000)
        self.assertFalse(nothing['available'])

    def test_the_fingerprint_names_openclaw_and_reads_no_openclaw_setting(self):
        with tempfile.TemporaryDirectory() as root:
            out = adapter.fingerprint(root)
        self.assertEqual(out['fingerprint']['components']['host'], 'openclaw')
        self.assertTrue(out['integration']['hook_entries_present'])
        self.assertFalse(out['integration']['effective_settings_verified'])


# The plugin reads importance cues with a copy of these rules; Setup's own test (tests/test_openclaw_770_oc.py) runs the
# plugin on the same table, so the two stay in step.
CUE_TABLE = [
    ('This is important: the beds face south.', 'explicit'), ('We decided to use raised beds.', 'decision'),
    ('Is this important?', None), ('not important at all.', None), ('From now on, use metric units.', 'steer'),
    ('Name one vegetable.', None), ('> this is important\nok', None), ('```this is important``` fine', None),
    ('Milestone reached: the plan is done.', 'milestone'), ('Let\'s go with option B.', 'decision'),
    ('For the record, the shed stays.', 'explicit'), ('Remember this: water at dawn.', 'explicit'),
]


class CueTableTests(unittest.TestCase):
    def test_the_plugins_cue_table_follows_the_engines_rules(self):
        from memory_v65_priority import cue
        for text, code in CUE_TABLE:
            self.assertEqual(cue(text), code, text)


class HookShapeTests(unittest.TestCase):
    def setUp(self):
        self.hook = hook_module()

    def test_only_the_plugins_own_shape_is_openclaw(self):
        self.assertIsNone(self.hook._openclaw_issue(plugin_event('UserPromptSubmit')))
        self.assertIsNone(self.hook._openclaw_issue(plugin_event('Stop', session=SESSION + '.' + REVISION)))
        claude = {'hook_event_name': 'UserPromptSubmit', 'session_id': SESSION, 'cwd': '/fixture/garden',
                  'transcript_path': '/Users/x/.claude/projects/p/' + SESSION + '.jsonl', 'prompt': 'made-up words'}
        self.assertEqual(self.hook._openclaw_issue(claude), 'other_app_event')
        self.assertEqual(self.hook._openclaw_issue({**plugin_event('UserPromptSubmit'), 'prompt': 'made-up words'}),
                         'other_app_event')
        self.assertEqual(self.hook._openclaw_issue({**plugin_event('UserPromptSubmit'), 'openclaw': {}}), 'not_the_openclaw_plugin')
        self.assertEqual(self.hook._openclaw_issue(plugin_event('UserPromptSubmit', session='chat-1')), 'no_session')
        self.assertEqual(self.hook._openclaw_issue(plugin_event('UserPromptSubmit', cwd='relative/folder')), 'no_workspace')
        self.assertEqual(self.hook._openclaw_issue(plugin_event('Notification')), 'not_an_openclaw_event')
        with mock.patch.object(self.hook, '_find_project', side_effect=AssertionError('no project is read')):
            self.assertIsNone(self.hook._handle(claude, 'openclaw'))
        self.assertEqual(self.hook._OUTCOME['code'], 'not_openclaw')

    def test_answers_in_the_plugins_shape(self):
        answer = self.hook._format_handled('UserPromptSubmit', {}, 'openclaw', '', {'message': 'PROJECT MEMORY CAPTURE REQUIRED.'})
        self.assertEqual(answer, {'openclaw': {'format': 1, 'context': 'PROJECT MEMORY CAPTURE REQUIRED.'}})
        request = {'message': 'PROJECT MEMORY CHECKPOINT REQUEST CPREQ-1', 'continue_turn': True}
        self.assertEqual(self.hook._format_handled('Stop', {}, 'openclaw', '', request),
                         {'openclaw': {'format': 1, 'revise': 'PROJECT MEMORY CHECKPOINT REQUEST CPREQ-1'}})
        self.assertIsNone(self.hook._format_handled('Stop', {}, 'openclaw', '', {'message': 'a note', 'continue_turn': False}))
        for name in ('PreCompact', 'PostCompact', 'PostToolUse'):
            self.assertIsNone(self.hook._format_handled(name, {}, 'openclaw', '', {'message': 'x', 'manual_block_recommended': True}))
        self.assertEqual(self.hook._additional_context('SessionStart', 'moved', 'openclaw'),
                         {'openclaw': {'format': 1, 'context': 'moved'}})
        self.assertEqual(self.hook.HOOK_CAPABILITIES_BY_HOST['openclaw'],
                         ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'PreCompact', 'PostCompact', 'Stop'))


class GrantTests(unittest.TestCase):
    def state_file(self, root, entry):
        folder = tempfile.mkdtemp(prefix='pm770-oc-state-'); self.addCleanup(lambda: __import__('shutil').rmtree(folder))
        path = Path(folder) / 'installation.json'
        path.write_text(json.dumps({'projects': {str(root): entry}}), encoding='utf-8')
        os.chmod(path, 0o600)
        return path

    def test_openclaws_own_switch_and_only_its_own(self):
        root = Path(tempfile.mkdtemp(prefix='pm770-oc-root-')).resolve(); self.addCleanup(root.rmdir)
        grant = {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': 1000}
        on = self.state_file(root, {'hosts': ['openclaw'], 'openclaw_grant': grant})
        self.assertEqual(grants.openclaw_switch(root, on), {'active': True, 'grant': {'grant_id': grant['grant_id'], 'granted_ms': 1000}})
        claude_only = self.state_file(root, {'hosts': ['openclaw', 'claude-code'], 'claude_code_grant': grant})
        self.assertEqual(grants.openclaw_switch(root, claude_only)['reason'], 'switch_off')
        self.assertEqual(grants.claude_code_switch(root, claude_only)['active'], True)
        not_set_up = self.state_file(root, {'hosts': ['claude-code'], 'openclaw_grant': grant})
        self.assertEqual(grants.openclaw_switch(root, not_set_up)['reason'], 'project_not_set_up_for_openclaw')

    def test_the_grant_covers_openclaw_chats_only(self):
        self.assertIn(grants.OPENCLAW_MODE, grants.MODES)
        self.assertEqual(grants.HOSTS[grants.OPENCLAW_MODE], ('openclaw:', 'OpenClaw'))
        grant = {'grant_id': str(uuid.uuid4()), 'granted_ms': 1000}
        challenge = {k: None for k in ('project_id', 'store_epoch', 'agent_id', 'task_run_id', 'worktree_id',
                                       'context_generation', 'input_revision', 'binding_revision', 'selected_request_ref',
                                       'snapshot_sha256', 'invocation_nonce')}
        challenge.update(saved_request={}, host_session_key='openclaw:' + SESSION)
        basis = grants.coverage_basis(challenge, grant, grants.OPENCLAW_MODE)
        self.assertEqual(basis['mode'], 'openclaw_standing_grant')
        for key in ('claude-code:' + SESSION, 'cowork:' + SESSION):
            with self.assertRaises(ValueError):
                grants.coverage_basis({**challenge, 'host_session_key': key}, grant, grants.OPENCLAW_MODE)
        with self.assertRaises(ValueError):
            grants.coverage_basis(challenge, grant, grants.CLAUDE_CODE_MODE)
        self.assertIn('OpenClaw saving is off', grants.off_message(grants.OPENCLAW_MODE))

    def test_every_coverage_check_knows_the_openclaw_grant(self):
        import memory_v62_reconcile as reconcile
        self.assertIn('openclaw_standing_grant', reconcile.CURRENT_REQUEST_COVERAGE)
        self.assertIn('openclaw_standing_grant', reconcile.STANDING_GRANT_COVERAGE)
        for name in ('memory_v62_context.py', 'memory_v62_commit.py', 'memory_v62_completion.py', 'memory_v62_recovery.py'):
            source = (SCRIPTS / name).read_text(encoding='utf-8')
            self.assertEqual(source.count("'claude_code_standing_grant'"), source.count("'openclaw_standing_grant'"), name)


class OpenClawHookTests(auto_cases.AutomaticBindingTests):
    for _name in [n for n in dir(auto_cases.AutomaticBindingTests) if n.startswith('test')]:   # only this file's tests
        locals()[_name] = None

    def fresh(self, enabled=True):
        f = super().fresh()
        with (f.memory / 'config.yaml').open('a') as stream:
            stream.write('  v65_openclaw_enabled: ' + ('true' if enabled else 'false') + '\n')
        return f

    def call(self, f, name, session=SESSION, run=RUN, **extra):
        event = plugin_event(name, cwd=str(f.db.parent.parent), session=session, run=run, **extra)
        with mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '1', 'PROJECT_MEMORY_TASK_RUN_ID': ''}):
            handled, out = f.hook.handle(str(f.db.parent.parent), str(f.db), str(SCRIPTS / 'memory_db.py'), event, 'openclaw')
        self.assertTrue(handled, out)
        return out

    def pending(self, f):
        return self.query(f, "SELECT event_id FROM pm_input_events WHERE state='pending'")

    def watch(self, f):
        return json.loads(self.query(f, 'SELECT state_json FROM pm65_watch', plane='continuity')[0]['state_json'])

    def test_each_message_is_recorded_once_and_the_chat_is_bound(self):
        f = self.fresh()
        out = self.call(f, 'UserPromptSubmit', message_id=RUN)
        self.assertIn('PROJECT MEMORY CAPTURE REQUIRED', out['message'])
        self.assertIn('host_session_key openclaw:' + SESSION + ', agent_id root', out['message'])
        self.assertEqual(out['v65_host'], 'openclaw')
        runs = self.query(f, 'SELECT * FROM pm_task_runs')
        self.assertEqual([r['host_session_key'] for r in runs], ['openclaw:' + SESSION])
        self.assertEqual(len(self.pending(f)), 1)
        # The same run again (a repeated hook call) is an exact replay; the next message is a new notice.
        self.call(f, 'UserPromptSubmit', message_id=RUN)
        self.assertEqual(len(self.pending(f)), 1)
        second = str(uuid.uuid4())
        self.call(f, 'UserPromptSubmit', run=second, message_id=second)
        self.assertEqual(len(self.pending(f)), 2)
        # After /new the session keeps its id but has a new revision: a new chat with its own task.
        chat = SESSION + '.' + REVISION
        out = self.call(f, 'UserPromptSubmit', session=chat, run=str(uuid.uuid4()), message_id=str(uuid.uuid4()))
        self.assertIn('openclaw:' + chat, out['message'])
        self.assertEqual(sorted(r['host_session_key'] for r in self.query(f, 'SELECT * FROM pm_task_runs')),
                         sorted(['openclaw:' + SESSION, 'openclaw:' + chat]))
        self.assertNotIn('made-up', json.dumps(self.query(f, 'SELECT * FROM pm_input_events')))

    def test_counts_tools_and_stop_feed_the_scheduler(self):
        f = self.fresh()
        self.call(f, 'UserPromptSubmit', message_id=RUN, priority_cue='explicit')
        self.assertEqual(self.watch(f)['priority_checkpoint']['cue'], 'explicit')
        for index in range(3):
            self.call(f, 'PostToolUse', tool_name='exec', tool_call_id='call-' + str(index), tool_response_bytes=100)
        observed = self.watch(f)['capability_observation']
        self.assertEqual(observed['command_tool_events'], 3)
        out = self.call(f, 'Stop', stop_hook_active=False, event_id='stop-' + RUN,
                        usage={'used_tokens': 12000, 'window_tokens': 32768, 'model': 'fixture-model'})
        self.assertTrue(out['operation_result']['ok'], out)
        state = self.watch(f)
        self.assertEqual(state['last_sample']['source'], 'openclaw_reported_usage')
        self.assertEqual((state['last_sample']['used_tokens'], state['last_sample']['window_tokens']), (12000, 32768))
        fingerprint = self.query(f, 'SELECT fingerprint_json FROM pm65_host_fingerprints', plane='continuity')[0]
        self.assertEqual(json.loads(fingerprint['fingerprint_json'])['components']['host'], 'openclaw')
        # The marked message's own checkpoint: capture first (nothing is captured yet), delivered as one revise pass at
        # the end of the turn, naming OpenClaw's own tool names.
        self.assertTrue(out['continue_turn'], out)
        answer = hook_module()._format_handled('Stop', {}, 'openclaw', '', out)
        self.assertIn('PROJECT MEMORY CAPTURE NEEDED', answer['openclaw']['revise'])
        self.assertIn('project-memory__memory_checkpoint_task', answer['openclaw']['revise'])
        # One revise pass per turn: the same turn's Stop again continues nothing.
        again = self.call(f, 'Stop', stop_hook_active=False, event_id='stop-again-' + RUN,
                          usage={'used_tokens': 12100, 'window_tokens': 32768})
        self.assertFalse(again['continue_turn'])

    def test_compaction_is_reported_and_never_blocked(self):
        f = self.fresh()
        self.call(f, 'UserPromptSubmit', message_id=RUN)
        out = self.call(f, 'PreCompact', trigger='auto')
        self.assertIsNone(hook_module()._format_handled('PreCompact', {}, 'openclaw', '', out))
        self.assertTrue(out['operation_result']['ok'], out)
        out = self.call(f, 'PostCompact', trigger='auto')
        self.assertTrue(out['operation_result']['ok'], out)
        self.assertIsNone(hook_module()._format_handled('PostCompact', {}, 'openclaw', '', out))

    def test_switched_off_no_task_is_bound(self):
        f = self.fresh(enabled=False)
        out = self.call(f, 'UserPromptSubmit', message_id=RUN)
        self.assertIsNone(out['v65_host'])
        self.assertEqual(self.query(f, 'SELECT * FROM pm_task_runs'), [])


if __name__ == '__main__':
    unittest.main()
