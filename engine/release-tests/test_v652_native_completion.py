# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""LIVE-TEST-3: a native chat could prepare but never complete its request.

Each MCP call builds a fresh core. The Codex server registered the current-turn
observer only for prepare_context, and completion/resume required a separately
registered attestor, so request_complete always refused with
REQUEST_RECOVERY_INCOMPLETE. Disposable stores and labelled synthetic host
metadata only; not desktop proof.
"""
import asyncio
from contextvars import ContextVar
import importlib.util
from pathlib import Path
import unittest
from unittest import mock
import uuid
from test_v620_m1 import M1Fixture
import test_v620_m2_completion as completion_cases
import test_routine_save_641 as routine_cases


class NativeCompletionTests(M1Fixture):
    for _cls in (completion_cases.CompletionTests, routine_cases.RoutineSaveTests):
        for _name,_fn in vars(_cls).items():
            if callable(_fn) and not _name.startswith('test_'):locals()[_name]=_fn

    def fresh_native_call(self,f,turn=None):
        # What a new MCP call has: no portable attestor and, inside a native
        # turn, a new single-use observer for that turn.
        f.core.recovery_input_attestor=None;f.core.current_request_observer=None
        if turn is not None:self.native(f,turn=turn,capture=False)

    def native_ready(self):
        f,saved=self.completion_fixture()
        self.fresh_native_call(f)
        self.native(f,turn='finish-turn')
        prepared=f.core.execute('prepare_context',self.prepare_request(f,input_mode='current_request'))
        self.assertTrue(prepared['ok'],prepared);self.assertTrue(prepared['data']['mutation_ready'],prepared)
        f.source_context=prepared['data']['context_id']
        return f

    def test_native_current_turn_completes_the_request_without_a_form(self):
        f=self.native_ready();self.fresh_native_call(f,'finish-turn')
        out=f.core.execute('request_complete',self.complete_request(f))
        self.assertTrue(out['ok'],out);self.assertEqual(out['data']['completion_state'],'completion_pending')
        self.drain(f,out['receipt_id']);self.fresh_native_call(f,'finish-turn')
        read=f.core.execute('resume_task',self.resume_request(f))
        self.assertTrue(read['ok'],read);self.assertEqual(read['data']['completion_state'],'completed',read)
        self.assertFalse(read['data']['mutation_ready'])

    def outcome(self,f,turn):
        self.fresh_native_call(f,turn)
        read=f.core.execute('resume_task',self.resume_request(f))
        return read['ok'],read['status'],(read.get('error') or {}).get('code'),read['data'].get('completion_state')

    def test_plain_resume_reads_do_not_start_depending_on_the_observer(self):
        # An uncaptured native turn reads exactly as a call without an observer.
        f=self.native_ready()
        self.assertEqual(self.outcome(f,'uncaptured-turn'),self.outcome(f,None))
        self.fresh_native_call(f,'finish-turn')
        out=f.core.execute('request_complete',self.complete_request(f));self.assertTrue(out['ok'],out)
        pending=self.outcome(f,'uncaptured-turn')
        self.assertEqual(pending,self.outcome(f,None));self.assertNotEqual(pending[3],'completed')

    def test_without_the_native_observer_completion_still_refuses(self):
        f=self.native_ready();self.fresh_native_call(f)
        before=self.sqlstate(f)
        out=f.core.execute('request_complete',self.complete_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(out['error']['code'],'REQUEST_RECOVERY_INCOMPLETE')
        self.assertEqual(before,self.sqlstate(f))

    def test_a_newer_turn_cannot_complete_with_the_old_capture(self):
        f=self.native_ready()
        # A new native turn arrives that nobody captured.
        self.observe(f);self.fresh_native_call(f,'newer-turn')
        before=self.sqlstate(f)
        out=f.core.execute('request_complete',self.complete_request(f))
        self.assertFalse(out['ok'],out);self.assertEqual(before,self.sqlstate(f))


class ServerRegistrationTests(unittest.TestCase):
    """The Codex MCP server gives each completion/resume call its own observer."""
    def server(self):
        path=Path(__file__).resolve().parents[1]/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'
        import sys
        before=list(sys.path);self.addCleanup(lambda:sys.path.__setitem__(slice(None),before))
        spec=importlib.util.spec_from_file_location('native_completion_test_server',path)
        server=importlib.util.module_from_spec(spec);spec.loader.exec_module(server)
        return server

    def capabilities_for(self,operation,request_extra=None):
        server=self.server();seen={}
        current=ContextVar('synthetic-native-turn')
        context=type('Context',(),{})();context.meta={'x-codex-turn-metadata':{'thread_id':'thread-1','turn_id':'turn-1'}}
        context.session=object();token=current.set(context);self.addCleanup(current.reset,token)
        def invoke(root,op,request,capabilities):
            seen.update(capabilities);return {'ok':True,'data':{}}
        health=mock.Mock();health.begin.return_value=object();health.finish.return_value={'state':'unknown'}
        request={'api_version':2,'host_session_key':'codex:thread-1','agent_id':'root',**(request_extra or {})}
        with mock.patch('mcp.server.lowlevel.server.request_ctx',current),\
                mock.patch.object(server,'resolve_project',return_value='/synthetic/project'),\
                mock.patch.object(server,'invoke_v61',side_effect=invoke),\
                mock.patch.object(server,'SERVER_HEALTH',health),\
                mock.patch.object(server,'attach_report',side_effect=lambda result,*a,**k:result):
            asyncio.run(server.invoke_native('/synthetic/project',operation,request))
        return seen

    def test_completion_resume_and_prepare_get_a_current_turn_observer(self):
        for operation,extra in (('request_complete',None),('resume_task',None),('prepare_context',{'input_mode':'current_request'})):
            with self.subTest(operation=operation):
                seen=self.capabilities_for(operation,extra)
                self.assertEqual(seen.get('current_request_observer',{}).get('coverage'),'mcp_current_request')

    def test_other_operations_and_human_confirmation_get_none(self):
        for operation,extra in (('commit_memory',None),('request_status',None),('prepare_context',{'input_mode':'human_confirmation'})):
            with self.subTest(operation=operation):
                self.assertNotIn('current_request_observer',self.capabilities_for(operation,extra))


if __name__=='__main__':
    import unittest;unittest.main()
