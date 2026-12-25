# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Metadata privacy/bounds and real SDK registration with synthetic request context."""
import asyncio
from contextvars import ContextVar
import importlib.util
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

PACKAGE=Path(__file__).resolve().parents[1]
SCRIPTS=PACKAGE/'codex-skills-folder/project-memory/scripts'
sys.path.insert(0,str(SCRIPTS))
from memory_v65_meta_probe import describe,serialize,current_request,MAX_REPLY_BYTES,MAX_KEY_PATHS


class MetadataKeyTests(unittest.TestCase):
    def safe(self,result):
        self.assertLessEqual(len(serialize(result).encode()),MAX_REPLY_BYTES)
        for field in ('values_returned','memory_content_returned','mutation_ready','host_identity_verified',
                      'current_input_confirmed','recovery_budget_accounted','native_host_qualified'):
            self.assertIs(result[field],False,field)

    def test_native_dictionary_and_known_string_envelope_expose_only_key_paths(self):
        native={'thread_id':'SECRET-chat','turn_id':'SECRET-turn','nested':{'agent_id':'SECRET-agent'}}
        for value in (native,json.dumps(native)):
            result=describe({'progressToken':'SECRET-progress','x-codex-turn-metadata':value})
            self.safe(result);self.assertTrue(result['complete'])
            self.assertIn(['x-codex-turn-metadata','thread_id'],result['metadata_key_paths'])
            self.assertIn(['x-codex-turn-metadata','nested','agent_id'],result['metadata_key_paths'])
            self.assertNotIn('SECRET',serialize(result))

    def test_absent_empty_and_invalid_shapes_have_distinct_typed_outcomes(self):
        self.assertEqual(describe(None)['status'],'metadata_absent')
        self.assertEqual(describe({})['status'],'observed')
        for value in ('SECRET',42,[],object()):
            result=describe(value);self.safe(result);self.assertFalse(result['ok'])
            self.assertEqual(result['status'],'metadata_shape_unavailable')
            self.assertEqual(result['metadata_key_paths'],[])

    def test_key_count_depth_cycle_and_total_bytes_are_bounded(self):
        values=[{'key'+str(i):'SECRET' for i in range(10000)},
                {'one':{'two':{'three':{'four':'SECRET'}}}},
                {'long'+'a'*70:{'nested'+'b'*69:{'leaf'+str(i)+'c'*60:'SECRET' for i in range(100)}}}]
        cycle={};cycle['again']=cycle;values.append(cycle)
        for value in values:
            result=describe(value);self.safe(result);self.assertFalse(result['complete'])
            self.assertTrue(result['omitted_key_paths'])
            self.assertLessEqual(len(result['metadata_key_paths']),MAX_KEY_PATHS)
            self.assertNotIn('SECRET',serialize(result))

    def test_unsafe_or_nonstring_keys_are_omitted_without_echo(self):
        result=describe({'safe_key':'SECRET','secret@example.com':1,'/private/path':2,
            'line\nbreak':3,'名':4,'a'*81:5,7:'SECRET','C:/private/path':'SECRET'})
        self.safe(result);self.assertEqual(result['metadata_key_paths'],[['safe_key']])
        self.assertFalse(result['complete']);self.assertNotIn('SECRET',serialize(result))
        self.assertNotIn('secret@example.com',serialize(result))

    def test_protocol_namespaces_preserve_names_without_returning_identifiers(self):
        value={'io.modelcontextprotocol/related-task':{'taskId':'SECRET'},
               'vendor.example/session-info':{'session_id':'SECRET'}}
        result=describe(value);self.safe(result);self.assertTrue(result['complete'])
        self.assertIn(['io.modelcontextprotocol/related-task','taskId'],result['metadata_key_paths'])
        self.assertIn(['vendor.example/session-info','session_id'],result['metadata_key_paths'])
        self.assertNotIn('SECRET',serialize(result))

    def test_malformed_encoded_metadata_never_returns_parser_values(self):
        for value in ('{"thread_id":"SECRET",','{"same":1,"same":2}',
                      '{"x":NaN}','{"x":"'+'x'*8192+'"}','\ud800',
                      '['*1024+'0'+']'*1024,'[]'):
            result=describe({'x-codex-turn-metadata':value});self.safe(result)
            self.assertFalse(result['complete']);self.assertNotIn('SECRET',serialize(result))
            self.assertEqual(result['metadata_key_paths'],[['x-codex-turn-metadata']])

    def test_unknown_wrappers_and_lists_are_not_interpreted_as_identity(self):
        result=describe({'unknown_wrapper':'{"SECRET_FIELD":"SECRET_VALUE"}',
                         'items':[{'SECRET_FIELD':'SECRET_VALUE'}]})
        self.safe(result)
        self.assertEqual(result['metadata_key_paths'],[['items'],['unknown_wrapper']])
        self.assertNotIn('SECRET',serialize(result))
        self.assertIn('opaque',result['key_scope'])


class SDKMetadataProbeTests(unittest.TestCase):
    def server(self):
        path=PACKAGE/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'
        before=list(sys.path);self.addCleanup(lambda:sys.path.__setitem__(slice(None),before))
        spec=importlib.util.spec_from_file_location('metadata_probe_test_server',path)
        server=importlib.util.module_from_spec(spec);spec.loader.exec_module(server)
        return server

    def context(self,meta):
        current=ContextVar('synthetic-metadata-probe')
        class Context:
            @property
            def session(self):raise AssertionError('Probe must not access session/form channels.')
        context=Context();context.meta=meta;token=current.set(context)
        self.addCleanup(current.reset,token)
        return mock.patch('mcp.server.lowlevel.server.request_ctx',current)

    def tools(self,server,compact):
        captured={}
        def register(**metadata):
            def decorate(fn):captured[metadata['name']]=(fn,metadata);return fn
            return decorate
        server._register_v61_tools(register,compact=compact)
        return captured

    def decode(self,result):
        content=result.content if hasattr(result,'content') else result
        self.assertEqual(len(content),1);self.assertEqual(content[0].type,'text')
        self.assertLessEqual(len(content[0].text.encode()),MAX_REPLY_BYTES)
        return json.loads(content[0].text)

    def test_registration_has_no_arguments_and_one_compact_readonly_reply_in_both_modes(self):
        for compact in (False,True):
            server=self.server();fn,metadata=self.tools(server,compact)['memory_probe_request_meta']
            self.assertEqual(list(inspect.signature(fn).parameters),[])
            self.assertFalse(metadata['structured_output'])
            for key,wanted in [('readOnlyHint',True),('destructiveHint',False),('idempotentHint',True),('openWorldHint',False)]:
                self.assertIs(getattr(metadata['annotations'],key),wanted)
            with self.context({'x-codex-turn-metadata':{'thread_id':'SECRET','turn_id':'SECRET'}}):
                result=self.decode(asyncio.run(fn()))
            self.assertTrue(result['complete']);self.assertNotIn('SECRET',serialize(result))
            self.assertFalse(result['host_identity_verified'])
            with self.assertRaises(TypeError):asyncio.run(fn(metadata={'injected':'SECRET'}))

    def test_probe_never_enters_engine_project_resolution_health_or_form_paths(self):
        server=self.server();fn,_=self.tools(server,True)['memory_probe_request_meta']
        names=['resolve_project','invoke_v61','invoke_native']
        patches=[mock.patch.object(server,name,side_effect=AssertionError('No engine/project call')) for name in names]
        patches += [mock.patch.object(server.mdb,'_v61_adapter',side_effect=AssertionError('No memory serialization')),
                    mock.patch.object(server.SERVER_HEALTH,'begin',side_effect=AssertionError('No counters')),
                    mock.patch.object(server.SERVER_HEALTH,'finish',side_effect=AssertionError('No health lookup'))]
        from contextlib import ExitStack
        with ExitStack() as stack:
            for patch in patches:stack.enter_context(patch)
            stack.enter_context(self.context({'provided_key':'SECRET'}))
            out=self.decode(asyncio.run(fn()))
        self.assertEqual(out['metadata_key_paths'],[['provided_key']])
        self.assertFalse(out['mutation_ready'])

    def test_missing_context_absent_metadata_and_sdk_failures_are_explicit(self):
        empty=ContextVar('unbound-metadata-probe')
        with mock.patch('mcp.server.lowlevel.server.request_ctx',empty):
            result=current_request()
        self.assertEqual(result['status'],'sdk_context_unavailable');self.assertFalse(result['ok'])
        with self.context(None):self.assertEqual(current_request()['status'],'metadata_absent')
        class Broken:
            def model_dump(self,**kw):raise ValueError('SECRET credentials in SDK exception')
        with self.context(Broken()):result=current_request()
        self.assertEqual(result['status'],'metadata_inspection_unavailable')
        self.assertNotIn('SECRET',serialize(result));self.assertFalse(result['complete'])

    def test_real_sdk_model_reports_only_fields_explicitly_sent(self):
        from mcp.types import RequestParams
        with self.context(RequestParams.Meta()):result=current_request()
        self.assertEqual(result['metadata_key_paths'],[])
        meta=RequestParams.Meta(**{'progressToken':'SECRET','x-codex-turn-metadata':{'thread_id':'SECRET'}})
        with self.context(meta):result=current_request()
        self.assertEqual(result['metadata_key_paths'],[['progressToken'],['x-codex-turn-metadata'],['x-codex-turn-metadata','thread_id']])
        self.assertNotIn('SECRET',serialize(result))

    def test_actual_fastmcp_tool_schema_and_call_preserve_single_block(self):
        from mcp.server.fastmcp import FastMCP
        for compact in (False,True):
            server=self.server();app=FastMCP('metadata-probe-fixture')
            server._register_v61_tools(app.tool,compact=compact)
            tool=next(t for t in asyncio.run(app.list_tools()) if t.name=='memory_probe_request_meta')
            self.assertEqual(tool.inputSchema.get('properties',{}),{})
            self.assertTrue(tool.annotations.readOnlyHint)
            with self.context({'actual_sdk_key':'SECRET'}):
                result=self.decode(asyncio.run(app.call_tool('memory_probe_request_meta',{})))
            self.assertEqual(result['metadata_key_paths'],[['actual_sdk_key']])
            self.assertFalse(result['native_host_qualified'])

    def test_stdio_sdk_receives_metadata_separately_without_a_project_memory_store(self):
        from mcp import ClientSession,StdioServerParameters
        from mcp.client.stdio import stdio_client
        server=PACKAGE/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'
        with tempfile.TemporaryDirectory(prefix='pm650-meta-wire-') as directory, tempfile.TemporaryFile(mode='w+') as errors:
            root=Path(directory)
            params=StdioServerParameters(command=sys.executable,args=['-B',str(server),'--root',str(root)],
                env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1','MEMORY_PROJECT_ROOTS':''})
            async def run():
                async with stdio_client(params,errlog=errors) as (reader,writer):
                    async with ClientSession(reader,writer) as session:
                        await session.initialize()
                        tools=await session.list_tools()
                        self.assertIn('memory_probe_request_meta',[tool.name for tool in tools.tools])
                        native={'thread_id':'SECRET-fixture-chat','turn_id':'SECRET-fixture-turn'}
                        for value in (native,json.dumps(native)):
                            reply=await session.call_tool('memory_probe_request_meta',{},meta={
                                'x-codex-turn-metadata':value,
                                'io.modelcontextprotocol/related-task':{'taskId':'SECRET-fixture-task'}})
                            self.assertFalse(reply.isError);self.assertIsNone(reply.structuredContent)
                            out=self.decode(reply);self.assertTrue(out['complete'])
                            self.assertIn(['x-codex-turn-metadata','turn_id'],out['metadata_key_paths'])
                            self.assertIn(['io.modelcontextprotocol/related-task','taskId'],out['metadata_key_paths'])
                            self.assertNotIn('SECRET',serialize(out));self.assertFalse(out['host_identity_verified'])
                        empty=self.decode(await session.call_tool('memory_probe_request_meta',{}))
                        self.assertEqual(empty['metadata_key_paths'],[])
            asyncio.run(asyncio.wait_for(run(),20))
            self.assertEqual(list(root.iterdir()),[])
            errors.seek(0);self.assertNotIn('SECRET',errors.read())


if __name__=='__main__':unittest.main()
