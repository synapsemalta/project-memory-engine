# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Actual local MCP stdio, synthetic client, disposable roots; not Cowork proof."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid
import pytest
import psutil
from pmsetup.project_links import remember_project
from pmsetup.system import read_json,write_json
from test_cowork_dispatch_650 import PLUGIN,SCRIPTS,ROOT,fake_project,request,real_store,seeded_store,recovery_store
from project_memory_cowork_roots import RootRegistry,RootDenied
from project_memory_cowork_server import build_server,project_page


@contextlib.asynccontextmanager
async def session(loc,extra_env=None,extra_args=()):
    from mcp import ClientSession,StdioServerParameters
    from mcp.client.stdio import stdio_client
    bootstrap='import sys;sys.path.insert(0,sys.argv[1]);from project_memory_cowork_server import main;raise SystemExit(main(sys.argv[2:]))'
    params=StdioServerParameters(command=sys.executable,args=['-I','-B','-c',bootstrap,str(PLUGIN),'--registry-file',str(loc.state_file),*extra_args],
        env={**os.environ,'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1',**(extra_env or {})})
    with tempfile.TemporaryFile(mode='w+') as errors:
        async with stdio_client(params,errlog=errors) as (incoming,outgoing):
            async with ClientSession(incoming,outgoing) as client:
                await client.initialize();yield client


def decoded(result):
    assert result.structuredContent is None and len(result.content)==1
    return json.loads(result.content[0].text)


# 7.8.0: room for a slower test machine. A worker starts a Python process, checks its snapshot and loads the engine
# before it reaches its boundary; on a slower Windows test machine that took longer than these checks used to wait.
# These are upper bounds only: a fast machine returns as soon as the boundary is reached, and each check is the same.
BOUNDARY_SECONDS=60
CANCEL_SECONDS=30
REAP_SECONDS=30
# The engine's own deadline for the interrupted save (its worker is stopped 5 seconds after it).
SAVE_DEADLINE_MS=20000


async def wait_file(path):
    until=time.monotonic()+BOUNDARY_SECONDS
    while time.monotonic()<until:
        if path.exists():return
        await asyncio.sleep(.01)
    raise AssertionError('Disposable worker did not reach its expected boundary.')


async def cancel_request(client,rid,pending):
    from mcp import types
    from mcp.shared.exceptions import McpError
    await client.send_notification(types.ClientNotification(types.CancelledNotification(
        params=types.CancelledNotificationParams(requestId=rid,reason='Disposable cancellation test'))))
    with pytest.raises(McpError,match='Request cancelled'):
        await asyncio.wait_for(pending,CANCEL_SECONDS)


def test_sdk_cancellation_reaps_an_uncooperative_worker_before_removing_snapshot(loc):
    marker=loc.home/'worker-started.json'
    body=('import json,os,signal,time\nfrom pathlib import Path\n'
        'def execute_v61(*args,**kw):\n'
        ' if os.name!="nt":signal.signal(signal.SIGTERM,signal.SIG_IGN)\n'
        ' Path('+repr(str(marker))+').write_text(json.dumps({"pid":os.getpid()}))\n'
        ' time.sleep(60)\n return {"ok":True}\n')
    root=fake_project(loc,'one',body)
    async def run():
        child=None
        try:
            async with session(loc) as client:
                # Pinned SDK test instrumentation only: observe the next wire ID.
                rid=client._request_id
                pending=asyncio.create_task(client.call_tool('memory_discover',{'project_root':str(root),'request':request()}))
                await wait_file(marker);child=psutil.Process(json.loads(marker.read_text())['pid'])
                await cancel_request(client,rid,pending)
                until=time.monotonic()+REAP_SECONDS
                while time.monotonic()<until:
                    if not child.is_running() and not list((loc.data/'cowork-runtime').iterdir()):break
                    await asyncio.sleep(.01)
                assert not child.is_running(),'Cancelled worker survived the MCP request.'
                assert not list((loc.data/'cowork-runtime').iterdir())
                assert decoded(await client.call_tool('memory_connection_status',{}))['registry_available']
        finally:
            if child is not None and child.is_running():
                child.kill()
                try:child.wait(timeout=5)
                except psutil.TimeoutExpired:pass
    asyncio.run(run())


@pytest.mark.parametrize('interruption',['sdk_cancel','timeout'])
def test_interrupted_checkpoint_reply_can_be_inspected_without_repeating_the_save(loc,real_store,interruption):
    case,store=real_store;marker=loc.home/'committed-before-cancel.json'
    helper=store.root/'project_memory/scripts/memory_db.py'
    with helper.open('a') as stream:
        stream.write('\n_pm650_test_execute=execute_v61\n'
            'def execute_v61(db,operation,request,**kwargs):\n'
            ' result=_pm650_test_execute(db,operation,request,**kwargs)\n'
            ' if operation=="checkpoint_task" and result.get("ok") and not result.get("replayed"):\n'
            '  import json,os,time\n  from pathlib import Path\n'
            '  Path('+repr(str(marker))+').write_text(json.dumps({"pid":os.getpid(),"result":result}))\n'
            '  time.sleep(60)\n return result\n')
    state=read_json(loc.state_file);remember_project(state,store.root,'cowork');write_json(loc.state_file,state)
    # 7.8.0: the save gets SAVE_DEADLINE_MS (was 5,000): on a slower machine the engine ran out of time before the
    # save committed, so the worker never reached its boundary. The worker is still stopped 5 seconds after it.
    req=case.checkpoint_request(store,deadline_ms=SAVE_DEADLINE_MS)
    async def run():
        async with session(loc) as client:
            rid=client._request_id
            pending=asyncio.create_task(client.call_tool('memory_checkpoint_task',{'project_root':str(store.root),'request':req}))
            await wait_file(marker);saved=json.loads(marker.read_text())['result']
            if interruption=='sdk_cancel':
                await cancel_request(client,rid,pending)
            else:
                lost=decoded(await asyncio.wait_for(pending,SAVE_DEADLINE_MS/1000+5+CANCEL_SECONDS))
                assert not lost['ok'] and lost['error']['code']=='WORKER_TIMEOUT'
                assert lost['commit_state']=='unknown' and lost['continuity_committed'] is None
                assert lost['operation_id']==req['operation_id']
            inspection=case.resume_request(store,operation_id=req['operation_id'],active_request_ref=req['active_request_ref'],
                                           deadline_ms=SAVE_DEADLINE_MS)
            before=case.sqlstate(store)
            result=decoded(await client.call_tool('memory_call',{'project_root':str(store.root),'operation':'operation_status','request':inspection}))
            assert saved['continuity_committed'] and result['ok'] and result['receipt_id']==saved['receipt_id']
            assert case.sqlstate(store)==before
            assert result['data']['checkpoint_id']==saved['data']['checkpoint_id']
            replay=decoded(await client.call_tool('memory_checkpoint_task',{'project_root':str(store.root),'request':{**req,'request_id':str(uuid.uuid4())}}))
            assert replay['replayed'] and replay['receipt_id']==saved['receipt_id']
            assert case.query(store,'SELECT COUNT(*) n FROM pm_continuity_receipts WHERE operation_id=?',
                (req['operation_id'],),plane='continuity')==[{'n':1}]
    asyncio.run(run())


def test_real_stdio_catalog_is_api2_only_and_requires_explicit_roots(loc):
    root=fake_project(loc,'one')
    async def run():
        async with session(loc) as client:
            catalog=(await client.list_tools()).tools;names={item.name:item for item in catalog}
            # 6.7.1 (F63): + memory_note_message, one call that records a message in a chat without hooks.
            assert len(names)==19 and 'memory_note_message' in names
            assert 'memory_add_step' not in names and 'memory_upgrade' not in names
            for name,item in names.items():
                if name in {'memory_probe_request_meta','memory_list_projects','memory_connection_status'}:continue
                assert 'project_root' in item.inputSchema['required'] and 'request' in item.inputSchema['required']
            assert 'operation' not in names['memory_search_saved'].inputSchema['properties']
            assert names['memory_search_saved'].annotations.readOnlyHint
            out=decoded(await client.call_tool('memory_discover',{'project_root':str(root),'request':request()}))
            assert out['ok'] and out['data']['engine']=='one'
            assert (await client.call_tool('memory_discover',{'request':request()})).isError
    asyncio.run(run())


def test_metadata_probe_and_status_do_not_claim_identity_or_qualification(loc):
    fake_project(loc,'one')
    async def run():
        async with session(loc) as client:
            probe=decoded(await client.call_tool('memory_probe_request_meta',{},meta={'test_namespace':{'turn_id':'SECRET'}}))
            assert not probe['host_identity_verified'] and not probe['values_returned']
            assert 'SECRET' not in json.dumps(probe)
            status=decoded(await client.call_tool('memory_connection_status',{}))
            assert status['registry_available'] and status['current_input_identity']=='unavailable'
            assert not status['native_host_qualified'] and status['tier']=='unverified'
    asyncio.run(run())


def test_unregistered_scope_and_api1_refuse_over_real_stdio(loc):
    root=fake_project(loc,'one')
    async def run():
        async with session(loc) as client:
            unknown=decoded(await client.call_tool('memory_discover',{'project_root':str(root/'child'),'request':request()}))
            assert unknown['error']['code']=='ROOT_NOT_ACTIVATED' and unknown['commit_state']=='not_committed'
            old=decoded(await client.call_tool('memory_call',{'project_root':str(root),'operation':'add_step','request':request(api_version=1)}))
            assert old['error']['code']=='REQUEST_INVALID'
    asyncio.run(run())


def test_project_pagination_and_stale_cursor_are_bounded_and_read_only(loc):
    for name in ('one','two','three'):fake_project(loc,name)
    registry=RootRegistry(loc.state_file);before=loc.state_file.read_bytes()
    first=project_page(registry,1);second=project_page(registry,1,first['next_cursor'])
    assert first['has_more'] and set(first['roots']).isdisjoint(second['roots'])
    assert len(json.dumps(first).encode())<16384 and loc.state_file.read_bytes()==before
    state=read_json(loc.state_file);state['changed']=True;write_json(loc.state_file,state)
    with pytest.raises(RootDenied,match='changed'):project_page(registry,1,first['next_cursor'])


def test_real_checkpoint_and_recovery_inspection_through_mcp(loc,real_store):
    case,store=real_store;req=case.checkpoint_request(store)
    async def run():
        async with session(loc) as client:
            saved=decoded(await client.call_tool('memory_checkpoint_task',{'project_root':str(store.root),'request':req}))
            assert saved['ok'] and saved['continuity_committed'] and not saved['durable_committed']
            again=decoded(await client.call_tool('memory_checkpoint_task',{'project_root':str(store.root),'request':{**req,'request_id':str(uuid.uuid4())}}))
            assert again['replayed'] and again['receipt_id']==saved['receipt_id']
            resume=decoded(await client.call_tool('memory_resume_task',{'project_root':str(store.root),'request':case.resume_request(store)}))
            assert resume['data']['checkpoint']['payload_sha256']==saved['data']['payload_sha256']
            assert not resume['data']['mutation_ready'] and not resume['data']['current_input_confirmed']
            query=case.prepare_request(store);query['input_mode']='current_request'
            prepare=decoded(await client.call_tool('memory_prepare_context',{'project_root':str(store.root),'request':query}))
            assert prepare['error']['code']=='CURRENT_REQUEST_CAPTURE_REQUIRED' and not prepare['data']['mutation_ready']
    asyncio.run(run())


def test_ordinary_search_uses_discovered_scope_without_creating_a_task_or_context(loc,seeded_store):
    case,store=seeded_store;before=case.sqlstate(store)
    async def run():
        async with session(loc) as client:
            found=decoded(await client.call_tool('memory_discover',{'project_root':str(store.root),'request':request()}))
            scope=found['data']['registered_worktrees'][0]
            query=request(**store.identity2,worktree_id=scope['worktree_id'],expected_worktree_sha256=scope['observation_sha256'],query='Optional exact source used by this workflow',budget={'max_bytes':65536})
            result=decoded(await client.call_tool('memory_search_saved',{'project_root':str(store.root),'request':query}))
            assert result['ok'],result
            assert 'KNOWLEDGE-A' in {item['id'] for item in result['data']['relevant']}
            assert not result['data']['mutation_ready']
    asyncio.run(run());assert before==case.sqlstate(store)


# 7.8.0: a recovery package charges its read to the recovery ledger (the continuity plane), so the connector starts the
# project's background chores once no call has run for 5 seconds (project_memory_cowork_dispatch.schedule_background).
# Those chores run the store's waiting INDEX updates and tidy-up, which write the durable store: on a slower machine
# 5 quiet seconds passed while the server was still up and the chores' writes landed inside this check (meta
# pm_last_clock_ms moved and a 'maintenance' receipt appeared). They are a separate writer with tests of their own
# (test_cowork_background_671.py, test_cowork_background_reads_672.py), so these checks start the server with them
# off: what they prove is that the recovery package itself writes nothing durable.
NO_CHORES={'PROJECT_MEMORY_BACKGROUND':'off'}


def no_chores_ran(store):
    return not (store.root/'project_memory/runtime/background/status.json').exists()


def test_recovery_package_keeps_core_and_saved_record_with_exact_mcp_accounting(loc,recovery_store):
    case,store=recovery_store;before=case.sqlstate(store)['durable']
    async def run():
        async with session(loc,NO_CHORES) as client:
            outputs=[]
            for _ in range(2):
                result=await client.call_tool('memory_recovery_package',{'project_root':str(store.root),
                    'request':case.request(store,query='Optional exact source used by this workflow')})
                value=decoded(result);assert value['ok'],value;outputs.append((result,value))
                assert not value['data']['mutation_ready'] and not value['data']['recovery_complete']
            first=outputs[0][1]['data']['package'];second=outputs[1][1]['data']['package']
            assert first['header']['checkpoint_id']==store.saved['data']['checkpoint_id']
            assert first['core']['exact_next_action']=='Continue missing current batch outputs'
            assert [item['reference']['id'] for item in first['permanent']]==['KNOWLEDGE-A']
            assert 'delivered_in' in second['core']['objective']
            ledger=case.ledger(store)
            assert ledger['charged_bytes']==sum(len(result.content[0].text.encode())+600 for result,_ in outputs)
            assert ledger['reserved_bytes']==0
            assert ledger['charged_bytes']<=json.loads(ledger['allowance_json'])['max_bytes']
    asyncio.run(run());assert before==case.sqlstate(store)['durable'] and no_chores_ran(store)


def test_recovery_package_overflow_returns_no_partial_core_over_mcp(loc,recovery_store):
    case,store=recovery_store;before=case.sqlstate(store)['durable']
    async def run():
        async with session(loc,NO_CHORES) as client:
            result=await client.call_tool('memory_recovery_package',{'project_root':str(store.root),
                'request':case.request(store,budget={'max_bytes':2048})})
            value=decoded(result)
            assert value['error']['code']=='RECOVERY_BUDGET_EXCEEDED' and not value['ok']
            assert 'package' not in value['data'] and not value['data']['required_complete']
            assert len(result.content[0].text.encode())<=2048
            assert case.ledger(store)['charged_bytes']==len(result.content[0].text.encode())+600
    asyncio.run(run());assert before==case.sqlstate(store)['durable'] and no_chores_ran(store)


def test_probe_copy_matches_the_canonical_module():
    assert (PLUGIN/'pm_cowork_meta_probe.py').read_bytes()==(SCRIPTS/'memory_v65_meta_probe.py').read_bytes()


def test_cowork_health_reads_changed_plugin_fingerprint_through_mcp_without_store_writes(loc,real_store):
    case,store=real_store;plugin=loc.home/'inspected-plugin';manifest=plugin/'.claude-plugin/plugin.json'
    manifest.parent.mkdir(parents=True);manifest.write_text(json.dumps({'name':'project-memory-test','version':'6.5.0'}))
    before=case.sqlstate(store)
    async def run():
        async with session(loc,{'PROJECT_MEMORY_COWORK_PLUGIN_ROOT':str(plugin)}) as client:
            query=request(**{**store.identity2,'host_session_key':'cowork:fixture'},observation_scope='project')
            first=decoded(await client.call_tool('memory_health_status',{'project_root':str(store.root),'request':query}))
            assert first['ok'],first
            assert first['data']['fingerprint']['components']['host']=='cowork'
            assert first['data']['fingerprint']['components']['plugin_version']=='6.5.0'
            assert not first['data']['native_host_qualified'] and not first['data']['mutation_ready']
            manifest.write_text(json.dumps({'name':'project-memory-test','version':'6.5.1'}))
            second=decoded(await client.call_tool('memory_health_status',{'project_root':str(store.root),
                'request':{**query,'request_id':str(uuid.uuid4())}}))
            assert second['ok'] and second['data']['fingerprint']['sha256']!=first['data']['fingerprint']['sha256']
    asyncio.run(run());assert case.sqlstate(store)==before
