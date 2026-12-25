# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.3: a tidy-up pass saves when its calls come through the project's memory server.

Found in a live chat on 8.0.1: memory_consolidation_disposition with a promote answered
CURRENT_REQUEST_CAPTURE_REQUIRED at its step "prepare", every time, and a pass could save nothing. Each MCP call
builds a fresh core, and the server decides what that one call is given. It registered the current-request observer
for prepare_context, request_complete and resume_task only, so the prepare that the tidy-up makes inside the
disposition call had none. The 8.0.1 tests armed an observer by hand before every call and so never met it.

Here every call of a pass goes through the server's own front door (invoke_native) into a real core that holds
exactly what the server registered for that one call and nothing from the call before: for a chat with its own turn
identity, and for a chat that saves under the person's standing grant. The 8.0.1 tidy-up cases run again this way.
Disposable stores and labelled synthetic host contexts only; not desktop proof.
"""
import asyncio
from contextvars import ContextVar
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest import mock
import uuid

import test_v801_tidy_up as tidy
import test_v662_claude_code_saving as claude_cases

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'codex-skills-folder/project-memory/scripts'
SERVERS = {'codex': ROOT / 'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py',
           'claude': ROOT / 'claude-plugin-folder/project-memory/mcp-server/project_memory_server.py'}
# What a call can be given about the chat it comes from. A core built for one call has these from the server or not at all.
GIVEN = ('native_request_identity', 'current_request_observer', 'standing_grant', 'standing_grant_mode')
# The calls that check the captured current turn themselves: each is given its own single-use observer.
OBSERVED = {'prepare_context', 'request_complete', 'resume_task', 'consolidation_disposition'}
TURN = 'tidy-up-turn'            # the turn test_v801_tidy_up's chat is in


async def _inline(function, *args, **kwargs):
    """The server hands the core to a worker thread; a test store is used from the test's own thread."""
    return function(*args)


class ThroughTheServer:
    """From the chat's first own call on, every call on the fixture's core goes through the server's front door."""
    PLUGIN = 'codex'

    def server(self):
        before = list(sys.path); self.addCleanup(lambda: sys.path.__setitem__(slice(None), before))
        spec = importlib.util.spec_from_file_location('pm803_front_door_' + self.PLUGIN, SERVERS[self.PLUGIN])
        server = importlib.util.module_from_spec(spec); spec.loader.exec_module(server)
        return server

    def switch(self, f):
        """What Setup's switch "Claude Code may save without asking" reads as for this project, read again on every call."""
        if getattr(f, 'grant_off', False):
            return {'active': False, 'reason': 'switch_off'}
        return {'active': True, 'grant': {'grant_id': f.grant_id, 'granted_ms': claude_cases.GRANT_MS}}

    def wire(self, f):
        server, direct, root = self.server(), f.core.execute, str(f.memory.parent)
        session = f.identity2['host_session_key']
        if self.GRANT:
            f.grant_id = str(uuid.uuid4()); meta = {}
            spec = importlib.util.spec_from_file_location('memory_v651_standing_grant', SCRIPTS / 'memory_v651_standing_grant.py')
            grants = importlib.util.module_from_spec(spec); spec.loader.exec_module(grants)
            grants.claude_code_switch = lambda project: self.switch(f)
            modules = {'memory_v651_standing_grant': grants}
        else:
            meta = {'x-codex-turn-metadata': {'thread_id': session.split(':', 1)[1], 'turn_id': TURN}}; modules = {}
        f.given = []                                   # (operation, what the server gave that call)

        def as_a_fresh_core(project, operation, request, capabilities):
            if getattr(f, 'earlier_server', False) and operation == 'consolidation_disposition':
                # What the server of 8.0.1 and 8.0.2 gave this call: no observer.
                capabilities = {name: value for name, value in capabilities.items() if name != 'current_request_observer'}
            f.core.recovery_input_attestor = None
            for name in GIVEN:
                f.core.__dict__.pop(name, None)
            for name in GIVEN:
                if name in capabilities:
                    setattr(f.core, name, capabilities[name])
            f.given.append((operation, sorted(name for name in GIVEN if name in capabilities)))
            return direct(operation, request)

        def through(operation, request):
            current = ContextVar('synthetic-host-call'); context = type('Context', (), {})()
            context.meta = meta; context.session = object(); token = current.set(context)
            health = mock.Mock(); health.begin.return_value = object(); health.finish.return_value = {'state': 'unknown'}
            try:
                with mock.patch('mcp.server.lowlevel.server.request_ctx', current), \
                        mock.patch.dict(sys.modules, modules), \
                        mock.patch('anyio.to_thread.run_sync', new=_inline), \
                        mock.patch.object(server, 'resolve_project', return_value=root), \
                        mock.patch.object(server, 'invoke_v61', side_effect=as_a_fresh_core), \
                        mock.patch.object(server, 'SERVER_HEALTH', health), \
                        mock.patch.object(server, 'kick_background', lambda project: None), \
                        mock.patch.object(server, 'attach_report', side_effect=lambda result, *a, **k: result):
                    return asyncio.run(server.invoke_native(root, operation, dict(request)))
            finally:
                current.reset(token)
        f.core.execute = through

    def call(self, f, capture=False):
        if not hasattr(f, 'given'):
            self.wire(f)
        # What the helper arms by hand is replaced, call by call, by what the server gives that call.
        super().call(f, capture=capture)

    def given_to(self, f, operation):
        return [names for name, names in f.given if name == operation]

    def test_the_server_gives_a_disposition_call_what_its_own_save_needs(self):
        f = self.in_pass(3)
        out = self.dispose(f, [self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'kept_provisional')])
        self.assertTrue(out['ok'], out)
        saved = out['data']['saved']
        self.assertEqual(sorted((r['kind'], r['status']) for r in saved['records']), [('constraint', 'proposed'), ('step', 'recorded')])
        self.assertTrue(saved['read_back_verified'])
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertEqual((ended['data']['counts']['promoted'], ended['data']['counts']['proposed']), (1, 1))
        self.assertEqual(self.finish_request(f)['data']['completion_state'], 'completed')
        # The disposition call had an observer of its own; no other kind of call gained one.
        self.assertTrue(self.given_to(f, 'consolidation_disposition'))
        for operation, names in f.given:
            self.assertEqual('current_request_observer' in names, operation in OBSERVED, (operation, names))

    def test_notes_the_earlier_server_refused_are_saved_by_the_next_pass(self):
        """What a chat on 8.0.1 or 8.0.2 was left with: the save refused, its pass put off. The next pass saves the same notes."""
        f = self.in_pass(3); f.earlier_server = True
        def choices():
            return [self.promote(f.items[0]), self.propose(f.items[1]), self.choice(f.items[2], 'superseded')]
        out = self.dispose(f, choices())
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertEqual(out['error']['details']['tidy_up_step'], 'prepare'); self.assertEqual(self.records(f), [])
        ended = self.end(f, 'deferred'); self.assertTrue(ended['ok'], ended)
        f.earlier_server = False
        self.call(f, capture=True); self.prepare_here(f); self.read_queue(f); self.assertEqual(len(f.items), 3)
        self.call(f); self.begin(f)
        out = self.dispose(f, choices())
        self.assertTrue(out['ok'], out); self.assertTrue(out['data']['saved']['read_back_verified'])
        self.assertEqual(len(self.records(f)), 2)
        ended = self.end(f); self.assertTrue(ended['ok'], ended)
        self.assertEqual(self.finish_request(f)['data']['completion_state'], 'completed')


class TidyUpThroughTheServer(ThroughTheServer, tidy.TidyUpPromotes):
    """A chat with its own turn identity (Codex): every 8.0.1 tidy-up case, call by call through the server."""
    PLUGIN = 'codex'

    def test_the_call_is_given_the_turns_own_observer(self):
        f = self.in_pass(2)
        out = self.dispose(f, [self.promote(f.items[0]), self.choice(f.items[1], 'rejected')])
        self.assertTrue(out['ok'], out)
        self.assertEqual(self.given_to(f, 'consolidation_disposition')[-1], ['current_request_observer', 'native_request_identity'])
        self.assertEqual(f.core.current_request_observer['coverage'], 'mcp_current_request')


class TidyUpUnderAStandingGrantThroughTheServer(ThroughTheServer, tidy.TidyUpUnderAStandingGrant):
    """A chat that saves under the project's standing grant (Claude Code), through the Claude plugin's server."""
    PLUGIN = 'claude'

    def test_the_call_is_given_the_grant_and_its_observer(self):
        f = self.in_pass(2)
        out = self.dispose(f, [self.promote(f.items[0]), self.choice(f.items[1], 'rejected')])
        self.assertTrue(out['ok'], out)
        self.assertEqual(self.given_to(f, 'consolidation_disposition')[-1],
                         ['current_request_observer', 'standing_grant', 'standing_grant_mode'])
        self.assertEqual(f.core.current_request_observer['coverage'], 'claude_code_standing_grant')

    def test_with_the_switch_off_the_reply_says_how_to_turn_saving_on(self):
        f = self.in_pass(2); f.grant_off = True
        out = self.dispose(f, [self.promote(f.items[0])])
        self.assertFalse(out['ok'], out); self.assertEqual(out['error']['code'], 'CURRENT_REQUEST_CAPTURE_REQUIRED')
        self.assertEqual(out['data']['claude_code_saving']['reason'], 'switch_off')
        self.assertIn('Project Memory Setup', out['data']['claude_code_saving']['how_to_turn_on'])
        self.assertEqual(self.records(f), [])


class BothPluginsCarryTheSameServer(unittest.TestCase):
    def test_the_two_copies_of_the_server_are_the_same_file(self):
        self.assertEqual(SERVERS['codex'].read_bytes(), SERVERS['claude'].read_bytes())


if __name__ == '__main__':
    unittest.main()
