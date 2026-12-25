# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Claude Code saving under the person's standing per-project grant (6.6.2).

LIVE-TEST-10 (6.6.0): Claude Code's hooks captured the request and checkpoints
saved, but prepare_context refused CURRENT_REQUEST_CAPTURE_REQUIRED: Claude
Code's memory calls carry no verified chat or turn identity, so no save could be
prepared. 6.6.2 lets the person turn on "Claude Code may save without asking" for
one project in Setup; the project's own memory server rereads Setup's private
state on every call and registers the Cowork-style standing-grant observer for
claude-code: chats only. Disposable stores, temporary state files and labelled
synthetic host contexts only; not desktop proof.
"""
import asyncio
from contextvars import ContextVar
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import uuid

import test_v650_cowork_standing_grant as grant_cases
import test_v620_m2_completion as completion_cases

GRANT_MS = grant_cases.GRANT_MS
SCRIPTS = Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'
SERVER = Path(__file__).resolve().parents[1] / 'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'


def grant_module():
    spec = importlib.util.spec_from_file_location('pm662_test_standing_grant', SCRIPTS / 'memory_v651_standing_grant.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


class ClaudeGrantHelpers(grant_cases.GrantHelpers):
    SESSION, HOST = 'claude-code:session-A', 'claude-code'

    def grant(self, f, grant_id=None, mode='claude_code_standing_grant'):
        # Wired the way the project's memory server does it for one call.
        grants = f.module.load_module('pm662_test_grant', 'memory_v651_standing_grant.py')
        value = {'grant_id': grant_id or str(uuid.uuid4()), 'granted_ms': GRANT_MS}
        f.core.standing_grant = dict(value)
        f.core.standing_grant_mode = mode
        f.core.current_request_observer = grants.registration(value, mode)
        return value

    def revoke(self, f):
        for name in ('standing_grant', 'standing_grant_mode', 'current_request_observer'):
            f.core.__dict__.pop(name, None)

    def granted_context(self):
        f = self.ready(); self.capture_current(f); grant = self.grant(f)
        prepared = self.prepare_granted(f)
        self.assertTrue(prepared['ok'], prepared.get('error'))
        f.source_context = prepared['data']['context_id']
        return f, grant, prepared


class ClaudeCodeGrantTests(ClaudeGrantHelpers):
    def test_granted_claude_code_chat_saves_without_a_form_or_a_human_claim(self):
        f, grant, prepared = self.granted_context()
        data = prepared['data']
        self.assertFalse(data['current_input_confirmed'])
        self.assertTrue(data['current_request_bound'])
        self.assertEqual(data['input_basis'], 'standing_project_grant')
        self.assertEqual(data['fresh_evidence']['capture_coverage'], 'claude_code_standing_grant')
        self.assertIn(grant['grant_id'], json.dumps(data))
        saved = f.core.execute('commit_memory', self.source_request(f))
        self.assertTrue(saved['ok'], saved.get('error'))
        self.assertTrue(saved['durable_committed'])
        manifest = json.loads(self.query(f, 'SELECT validation_manifest_json FROM pm_commits WHERE receipt_id=?',
                                         (saved['receipt_id'],))[0]['validation_manifest_json'])
        self.assertEqual(manifest['input_basis'], {'coverage': 'claude_code_standing_grant', 'grant': grant})

    def test_without_the_switch_claude_code_cannot_save(self):
        f = self.ready(); self.capture_current(f)
        before = self.sqlstate(f)['durable']
        out = self.prepare_granted(f)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertFalse(out['data']['mutation_ready'])
        self.assertEqual(before, self.sqlstate(f)['durable'])

    def test_switching_off_or_replacing_the_grant_stops_the_next_save(self):
        for change in ('off', 'new_grant'):
            with self.subTest(change=change):
                f, _, _ = self.granted_context()
                if change == 'off': self.revoke(f)
                else: self.grant(f)
                before = self.sqlstate(f)['durable']
                out = f.core.execute('commit_memory', self.source_request(f))
                self.assertFalse(out['ok'])
                self.assertEqual(out['error']['code'], 'REBASE_REQUIRED')
                self.assertIn('Claude Code saving is off', out['error']['message'])
                self.assertFalse(out['durable_committed'])
                self.assertEqual(before, self.sqlstate(f)['durable'])

    def test_a_save_prepared_under_the_claude_code_grant_is_not_committed_as_cowork(self):
        # The same grant ID registered as another host's grant does not carry over.
        f, grant, _ = self.granted_context()
        self.grant(f, grant['grant_id'], mode='cowork_standing_grant')
        before = self.sqlstate(f)['durable']
        out = f.core.execute('commit_memory', self.source_request(f))
        self.assertFalse(out['ok']); self.assertEqual(out['error']['code'], 'REBASE_REQUIRED')
        self.assertEqual(before, self.sqlstate(f)['durable'])

    def test_the_grant_never_approves_operative_knowledge(self):
        f, _, _ = self.granted_context()
        request = self.source_request(f, mutations=[{'action': 'create', 'kind': 'decision', 'id': 'DEC-CC-GRANT',
            'expected_version': 0, 'status': 'accepted',
            'content': {'summary': 'Unattended acceptance attempt', 'body': 'Must need approval.'}}],
            output_records={'batch-manifest': [{'kind': 'decision', 'id': 'DEC-CC-GRANT'}]})
        out = f.core.execute('commit_memory', request)
        self.assertFalse(out['ok'])
        self.assertIn('approval', out['error']['message'])
        self.assertFalse(out['durable_committed'])

    def test_discovery_names_the_claude_code_grant(self):
        f = self.ready(); grant = self.grant(f)
        out = f.core.execute('discover', {'api_version': 2, 'request_id': str(uuid.uuid4())})
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['data']['claude_code_standing_grant']['granted_ms'], grant['granted_ms'])
        self.assertIn('Claude Code chats only', out['data']['claude_code_standing_grant']['scope'])
        self.assertNotIn('cowork_standing_grant', out['data'])

    def test_model_json_cannot_name_a_grant_mode(self):
        f = self.ready()
        module = f.module.load_module('pm662_test_adapter', 'memory_v61_adapter.py')
        with self.assertRaises(Exception):
            module.invoke(f.legacy, str(f.db), 'discover', {'api_version': 2},
                          adapter_capabilities={'standing_grant': {'grant_id': str(uuid.uuid4()), 'granted_ms': GRANT_MS},
                                                'standing_grant_mode': 'codex_standing_grant'})


class GrantNeverCrossesHostsTests(ClaudeGrantHelpers):
    def refused_for(self, session, mode):
        self.SESSION = session; self.HOST = session.split(':', 1)[0]
        f = self.ready(); self.capture_current(f); self.grant(f, mode=mode)
        return self.prepare_granted(f)

    def test_a_claude_code_grant_never_covers_a_cowork_or_codex_chat(self):
        for session in ('cowork:chat-A', 'codex:native-test-chat'):
            with self.subTest(session=session):
                out = self.refused_for(session, 'claude_code_standing_grant')
                self.assertFalse(out['ok'])
                self.assertEqual(out['error']['code'], 'CURRENT_REQUEST_CAPTURE_REQUIRED')
                self.assertIn('Claude Code', out['error']['message'])

    def test_a_cowork_grant_never_covers_a_claude_code_chat(self):
        out = self.refused_for('claude-code:session-A', 'cowork_standing_grant')
        self.assertFalse(out['ok'])
        self.assertEqual(out['error']['code'], 'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertIn('Cowork', out['error']['message'])


class ClaudeCodeCompletionTests(ClaudeGrantHelpers):
    drain = completion_cases.CompletionTests.drain
    complete_request = completion_cases.CompletionTests.complete_request

    def call(self, f, grant):
        f.core.recovery_input_attestor = None
        if grant is None: self.revoke(f)
        else: self.grant(f, grant['grant_id'])

    def test_granted_claude_code_chat_verifies_its_completion(self):
        f, grant, _ = self.granted_context()
        self.call(f, grant)
        saved = f.core.execute('commit_memory', self.source_request(f)); self.assertTrue(saved['ok'], saved.get('error'))
        self.drain(f, saved['receipt_id'])
        self.call(f, grant)
        out = f.core.execute('request_complete', self.complete_request(f)); self.assertTrue(out['ok'], out.get('error'))
        self.drain(f, out['receipt_id'])
        self.call(f, grant)
        read = f.core.execute('resume_task', self.resume_request(f))
        self.assertTrue(read['ok'], read.get('error'))
        self.assertEqual(read['data']['completion_state'], 'completed', read['data'].get('incomplete_reasons'))
        self.assertFalse(read['data']['current_input_confirmed'])
        self.assertFalse(read['data']['mutation_ready'])

    def test_with_the_switch_off_completion_stays_pending(self):
        f, grant, _ = self.granted_context()
        self.call(f, grant)
        saved = f.core.execute('commit_memory', self.source_request(f)); self.assertTrue(saved['ok'], saved.get('error'))
        self.drain(f, saved['receipt_id'])
        self.call(f, grant)
        out = f.core.execute('request_complete', self.complete_request(f)); self.assertTrue(out['ok'], out.get('error'))
        self.drain(f, out['receipt_id'])
        self.call(f, None)
        before = self.sqlstate(f)
        read = f.core.execute('resume_task', self.resume_request(f))
        self.assertNotEqual(read['data'].get('completion_state'), 'completed')
        self.assertEqual(before, self.sqlstate(f))


class ClaudeHookPathTests(ClaudeGrantHelpers):
    """The live shape: Claude Code's prompt hook opens the chat's automatic task, the
    model captures the request from the notice, then saves under the grant."""

    def hook_captured(self, session='5f0c8a52-2d7e-4b8e-9a43-1c6f0e9b7d21'):
        import test_v650_auto_binding as auto_cases
        import test_v620_m2_capture as capture_cases
        from test_v620_m1 import SCRIPTS as FIXTURE_SCRIPTS
        helper = auto_cases.AutomaticBindingTests(); self.addCleanup(helper.doCleanups)
        f = helper.fresh()
        event = {'session_id': session, 'cwd': str(f.db.parent.parent), 'hook_event_name': 'UserPromptSubmit',
                 'prompt_id': str(uuid.uuid4()), 'prompt': 'Write the weekly batch summary.'}
        with mock.patch.dict(os.environ, {'MEMORY_DIRECT_IO': '1', 'PROJECT_MEMORY_TASK_RUN_ID': ''}):
            handled, out = f.hook.handle(str(f.db.parent.parent), str(f.db), str(FIXTURE_SCRIPTS / 'memory_db.py'),
                                         event, 'claude-code')
        self.assertTrue(handled, out)
        self.assertTrue(out['automatic_binding']['created'], out)
        self.assertIn('claude-code:' + session, out['message'])
        row = self.query(f, 'SELECT * FROM pm_task_runs WHERE task_run_id=?', (out['task_run_id'],))[0]
        self.assertEqual(row['host_session_key'], 'claude-code:' + session)
        f.identity2.update({'host_session_key': 'claude-code:' + session, 'agent_id': 'root'})
        f.identity.update(task_run_id=row['task_run_id'], context_generation=0)
        cap = capture_cases.CaptureTests(); body = cap.body(f)
        body['scope']['task_id'] = row['task_id']; body['objective'] = 'Write the weekly batch summary.'
        body['required_outputs'] = ['batch-manifest']
        body['completion_conditions'] = [{'condition_id': 'saved-output', 'validator': 'manifest_fields_equal',
            'output_id': 'batch-manifest', 'expected': {'summary': 'Weekly batch 21–27 September 2026'}}]
        captured = f.core.execute('request_capture', cap.capture_request(f, body=body))
        self.assertTrue(captured['ok'], captured)
        f.active_request_id = body['active_request_id']
        plan, _ = self.reserve(f, typ='source_operation'); f.source_plan = plan
        return f

    def test_hook_bound_claude_code_chat_saves_under_the_grant(self):
        f = self.hook_captured()
        refused = f.core.execute('prepare_context', self.prepare_request(f, input_mode='current_request'))
        self.assertFalse(refused['ok']); self.assertEqual(refused['error']['code'], 'CURRENT_REQUEST_CAPTURE_REQUIRED')
        grant = self.grant(f)
        prepared = f.core.execute('prepare_context', self.prepare_request(f, input_mode='current_request'))
        self.assertTrue(prepared['ok'], prepared.get('error'))
        self.assertEqual(prepared['data']['input_basis'], 'standing_project_grant')
        self.assertFalse(prepared['data']['current_input_confirmed'])
        f.source_context = prepared['data']['context_id']
        saved = f.core.execute('commit_memory', self.source_request(f))
        self.assertTrue(saved['ok'], saved.get('error'))
        manifest = json.loads(self.query(f, 'SELECT validation_manifest_json FROM pm_commits WHERE receipt_id=?',
                                         (saved['receipt_id'],))[0]['validation_manifest_json'])
        self.assertEqual(manifest['input_basis'], {'coverage': 'claude_code_standing_grant', 'grant': grant})


class SetupSwitchReaderTests(unittest.TestCase):
    """The server reads Setup's private state file; anything unexpected reads as off."""

    def setUp(self):
        self.grants = grant_module()
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix='pm662-switch-')))
        self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp, ignore_errors=True))
        self.project = self.tmp / 'Project'; self.project.mkdir()
        self.state = self.tmp / 'installation.json'

    def write(self, entry=None, **extra):
        projects = {str(self.project): entry} if entry is not None else {}
        projects.update(extra)
        self.state.write_text(json.dumps({'projects': projects}))
        os.chmod(self.state, 0o600)

    def entry(self, hosts=('codex', 'claude-code'), grant=True):
        value = {'hosts': list(hosts), 'blocks': {}}
        if grant:
            value['claude_code_grant'] = {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': GRANT_MS,
                                          'granted_by': 'project_memory_setup'}
        return value

    def read(self):
        return self.grants.claude_code_switch(self.project, self.state)

    def test_on_for_exactly_this_claude_code_project(self):
        entry = self.entry(); self.write(entry)
        self.assertEqual(self.read(), {'active': True, 'grant': {
            'grant_id': entry['claude_code_grant']['grant_id'], 'granted_ms': GRANT_MS}})

    def test_off_reasons_are_codes_never_file_content(self):
        cases = {
            'switch_off': lambda: self.write(self.entry(grant=False)),
            'project_not_set_up_for_claude_code': lambda: self.write(self.entry(hosts=('codex',))),
            'project_not_set_up_in_setup': lambda: self.write(None, **{str(self.tmp / 'Other'): self.entry()}),
            'setup_state_unreadable': lambda: self.state.write_text('{"projects": {"a": 1, "a": 2}}'),
        }
        for reason, arrange in cases.items():
            with self.subTest(reason=reason):
                arrange(); os.chmod(self.state, 0o600)
                self.assertEqual(self.read(), {'active': False, 'reason': reason})
        self.state.unlink()
        self.assertEqual(self.read(), {'active': False, 'reason': 'setup_state_missing'})

    def test_malformed_or_inactive_grants_read_as_off(self):
        for grant in ({'state': 'revoked', 'grant_id': str(uuid.uuid4()), 'granted_ms': GRANT_MS},
                      {'state': 'active', 'grant_id': 'not-a-uuid', 'granted_ms': GRANT_MS},
                      {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': 'yesterday'}):
            with self.subTest(grant=grant):
                entry = self.entry(grant=False); entry['claude_code_grant'] = grant; self.write(entry)
                self.assertFalse(self.read()['active'])

    def test_a_cowork_grant_is_not_a_claude_code_grant(self):
        entry = self.entry(hosts=('claude-code', 'cowork'), grant=False)
        entry['cowork_grant'] = {'state': 'active', 'grant_id': str(uuid.uuid4()), 'granted_ms': GRANT_MS}
        self.write(entry)
        self.assertEqual(self.read(), {'active': False, 'reason': 'switch_off'})

    @unittest.skipIf(os.name == 'nt', 'POSIX ownership and mode bits')
    def test_a_shared_or_linked_state_file_reads_as_off(self):
        self.write(self.entry())
        os.chmod(self.state, 0o666)
        self.assertEqual(self.read(), {'active': False, 'reason': 'setup_state_unreadable'})
        os.chmod(self.state, 0o600)
        link = self.tmp / 'linked.json'; link.symlink_to(self.state)
        self.assertEqual(self.grants.claude_code_switch(self.project, link),
                         {'active': False, 'reason': 'setup_state_unreadable'})

    def test_state_location_is_setups_own_folder(self):
        self.assertEqual(self.grants.setup_state_file('darwin', '/Users/someone'),
                         Path('/Users/someone/Library/Application Support/Project Memory/installation.json'))
        self.assertEqual(self.grants.setup_state_file('win32', 'C:/Users/someone', {'LOCALAPPDATA': 'C:/Users/someone/AppData/Local'}),
                         Path('C:/Users/someone/AppData/Local/Project Memory/installation.json'))
        self.assertEqual(self.grants.setup_state_file('linux', '/home/someone'),
                         Path('/home/someone/.local/share/Project Memory/installation.json'))
        self.assertEqual(self.grants.setup_state_file('linux', '/home/someone', {'XDG_DATA_HOME': '/elsewhere'}),
                         Path('/home/someone/.local/share/Project Memory/installation.json'))
        self.assertIsNone(self.grants.setup_state_file('freebsd14', '/home/someone'))


class ServerSwitchTests(unittest.TestCase):
    """The project's memory server registers the Claude Code grant per call, only without native identity."""

    def server(self):
        before = list(sys.path); self.addCleanup(lambda: sys.path.__setitem__(slice(None), before))
        spec = importlib.util.spec_from_file_location('pm662_test_server', SERVER)
        server = importlib.util.module_from_spec(spec); spec.loader.exec_module(server)
        return server

    def call(self, operation, *, switch, meta=None, request_extra=None, result=None):
        server = self.server(); seen = {}; reads = []
        current = ContextVar('synthetic-claude-call')
        context = type('Context', (), {})(); context.meta = meta if meta is not None else {}
        context.session = object(); token = current.set(context); self.addCleanup(current.reset, token)

        def invoke(root, op, request, capabilities):
            seen.update(capabilities)
            return json.loads(json.dumps(result or {'ok': True, 'data': {}}))

        def switch_reader(root):
            reads.append(root); return switch
        health = mock.Mock(); health.begin.return_value = object(); health.finish.return_value = {'state': 'unknown'}
        session = 'codex:thread-1' if meta else 'claude-code:session-A'
        request = {'api_version': 2, 'host_session_key': session, 'agent_id': 'root', **(request_extra or {})}
        stub = importlib.util.module_from_spec(importlib.util.spec_from_file_location('memory_v651_standing_grant',
                                                                                       SCRIPTS / 'memory_v651_standing_grant.py'))
        stub.__spec__.loader.exec_module(stub); stub.claude_code_switch = switch_reader
        with mock.patch('mcp.server.lowlevel.server.request_ctx', current), \
                mock.patch.dict(sys.modules, {'memory_v651_standing_grant': stub}), \
                mock.patch.object(server, 'resolve_project', return_value='/synthetic/project'), \
                mock.patch.object(server, 'invoke_v61', side_effect=invoke), \
                mock.patch.object(server, 'SERVER_HEALTH', health), \
                mock.patch.object(server, 'attach_report', side_effect=lambda result, *a, **k: result):
            out = asyncio.run(server.invoke_native('/synthetic/project', operation, request))
        return seen, reads, out

    ON = {'active': True, 'grant': {'grant_id': '0b5b5d4c-8f5e-4c39-9d33-6f3d2f7f2a11', 'granted_ms': GRANT_MS}}
    OFF = {'active': False, 'reason': 'switch_off'}

    def test_prepare_complete_and_resume_get_the_claude_code_observer_while_on(self):
        for operation, extra in (('prepare_context', {'input_mode': 'current_request'}), ('request_complete', None), ('resume_task', None)):
            with self.subTest(operation=operation):
                seen, reads, _ = self.call(operation, switch=self.ON, request_extra=extra)
                self.assertEqual(reads, ['/synthetic/project'])
                self.assertEqual(seen['current_request_observer']['coverage'], 'claude_code_standing_grant')
                self.assertEqual(seen['standing_grant'], self.ON['grant'])
                self.assertEqual(seen['standing_grant_mode'], 'claude_code_standing_grant')

    def test_commit_carries_the_grant_but_no_observer(self):
        seen, _, _ = self.call('commit_memory', switch=self.ON)
        self.assertEqual(seen['standing_grant'], self.ON['grant'])
        self.assertNotIn('current_request_observer', seen)

    def test_codex_calls_never_read_or_use_the_claude_code_switch(self):
        seen, reads, _ = self.call('prepare_context', switch=self.ON, request_extra={'input_mode': 'current_request'},
                                   meta={'x-codex-turn-metadata': {'thread_id': 'thread-1', 'turn_id': 'turn-1'}})
        self.assertEqual(reads, [])
        self.assertNotIn('standing_grant', seen)
        self.assertEqual(seen['current_request_observer']['coverage'], 'mcp_current_request')

    def test_switched_off_registers_nothing_and_says_how_to_turn_it_on(self):
        seen, _, out = self.call('prepare_context', switch=self.OFF, request_extra={'input_mode': 'current_request'},
            result={'ok': False, 'error': {'code': 'CURRENT_REQUEST_CAPTURE_REQUIRED', 'message': 'x'}, 'data': {'mutation_ready': False}})
        self.assertNotIn('standing_grant', seen); self.assertNotIn('current_request_observer', seen)
        self.assertEqual(out['data']['claude_code_saving']['reason'], 'switch_off')
        self.assertIn('Project Memory Setup', out['data']['claude_code_saving']['how_to_turn_on'])
        _, _, found = self.call('discover', switch=self.OFF)
        self.assertEqual(found['data']['claude_code_saving']['active'], False)
        _, _, other = self.call('search_memory', switch=self.OFF)
        self.assertNotIn('claude_code_saving', other.get('data', {}))


if __name__ == '__main__':
    unittest.main()
