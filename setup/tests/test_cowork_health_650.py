# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Persistent server health with disposable engines and synthetic MCP clients."""
import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import uuid
import pytest
from test_cowork_dispatch_650 import PLUGIN,SCRIPTS,Dispatcher,fake_project,request,real_store,recovery_store
from test_cowork_mcp_650 import session,decoded
from project_memory_cowork_health import CoworkHealth,REQUIRED,SESSION
from project_memory_cowork_worker import execute,health_finalizer
from memory_v65_health import SETTLE_SECONDS
from pmsetup.project_links import remember_project
from pmsetup.system import read_json,write_json


def test_standalone_health_sources_match_the_canonical_modules():
    for name in ('memory_v65_adapter_base.py','memory_v65_health.py',
                 'memory_v65_health_tiers.py','memory_v65_mcp_health.py','memory_v65_adapter_cowork.py'):
        assert (PLUGIN/name).read_bytes()==(SCRIPTS/name).read_bytes()


def test_startup_and_reconnect_observe_only_public_connection_files(loc):
    marker=loc.home/'engine-must-not-start'
    root=fake_project(loc,'unselected',
        'from pathlib import Path\nPath('+repr(str(marker))+').touch()\n'
        'def execute_v61(*a,**k):return {"ok":True}\n')
    registry_before=loc.state_file.read_bytes()
    plugin=loc.home/'profile-plugin';manifest=plugin/'.claude-plugin/plugin.json'
    manifest.parent.mkdir(parents=True);manifest.write_text(json.dumps({'name':'project-memory-fixture','version':'6.5.0'}))
    async def run():
        async with session(loc,extra_args=['--plugin-root',str(plugin)]) as client:
            first_wire=await client.call_tool('memory_connection_status',{})
            first=decoded(first_wire);one=first['health_monitor']['connection_profile']
            assert one['available'] and one['plugin_version']=='6.5.0' and one['transport_code_complete']
            assert one['comparison_available'] and not one['changed_since_server_start']
            assert not one['project_selected'] and not one['store_accessed'] and one['engine_version'] is None
            assert first['health_monitor']['completed_project_calls']==0
            assert len(first_wire.content[0].text.encode())<4096
            manifest.write_text(json.dumps({'name':'project-memory-fixture','version':'6.5.1'}))
            changed=decoded(await client.call_tool('memory_connection_status',{}))
            two=changed['health_monitor']['connection_profile']
            assert two['changed_since_server_start'] and two['plugin_version']=='6.5.1'
            assert two['startup_fingerprint_sha256']==one['startup_fingerprint_sha256']
            assert two['current_fingerprint_sha256']!=one['current_fingerprint_sha256']
            assert two['capability_state']=='unverified' and not two['native_host_qualified']
        async with session(loc,extra_args=['--plugin-root',str(plugin)]) as client:
            fresh=decoded(await client.call_tool('memory_connection_status',{}))
            three=fresh['health_monitor']['connection_profile']
            assert fresh['health_monitor']['server_instance_id']!=first['health_monitor']['server_instance_id']
            assert not three['changed_since_server_start']
            assert three['current_fingerprint_sha256']==two['current_fingerprint_sha256']
            assert three['startup_fingerprint_sha256']==two['current_fingerprint_sha256']
    asyncio.run(run())
    assert not marker.exists() and loc.state_file.read_bytes()==registry_before
    assert not (loc.data/'cowork-runtime').exists()


def test_unavailable_startup_observation_is_explicit_and_cannot_leak_error_text(monkeypatch):
    import project_memory_cowork_health as health
    def failed():raise RuntimeError('PRIVATE-profile-data')
    monkeypatch.setattr(health,'transport_profile',failed)
    observer=CoworkHealth();result=observer.status()
    assert result['connection_profile']['reason']=='connection_profile_unavailable'
    assert not result['connection_profile']['available']
    assert not result['connection_profile']['store_accessed']
    assert 'PRIVATE-profile-data' not in json.dumps(result)
    assert result['completed_project_calls']==0 and result['tracked_roots']==0


def test_real_stdio_reports_silent_hooks_after_two_calls_and_reconnect_starts_idle(loc,real_store):
    case,store=real_store;before=case.sqlstate(store)
    query=request(**{**store.identity2,'host_session_key':'cowork:caller-supplied'},observation_scope='project')
    async def run():
        async with session(loc) as client:
            replies=[]
            for number in range(3):
                if number==2:
                    # Only calls whose own hook had time to arrive count as silent
                    # (memory_v65_health.SETTLE_SECONDS), so let both settle first.
                    await asyncio.sleep(SETTLE_SECONDS+0.5)
                out=decoded(await client.call_tool('memory_health_status',{'project_root':str(store.root),
                    'request':{**query,'request_id':str(uuid.uuid4())}}))
                assert out['ok'],out;replies.append(out['data']['server_health'])
            assert replies[0]['reason']=='idle_not_checked'
            assert replies[1]['completed_calls_since_hook']==1
            assert replies[2]['state']=='unavailable'
            assert replies[2]['reason']=='hooks_not_observed_unconfirmed'
            assert replies[2]['automatic_checkpointing']=='unavailable'
            assert not replies[2]['identity_exact'] and not replies[2]['native_host_qualified']
            assert replies[2]['capabilities']['native_identity']['state']=='unavailable'
            assert replies[2]['capabilities']['mcp_connection']['state']=='verified_in_use'
            status=decoded(await client.call_tool('memory_connection_status',{}))
            assert status['health_monitor']['completed_project_calls']==3
            assert status['health_monitor']['tracked_roots']==1
        async with session(loc) as client:
            fresh=decoded(await client.call_tool('memory_health_status',{'project_root':str(store.root),'request':query}))
            report=fresh['data']['server_health']
            assert report['server_instance_id']!=replies[0]['server_instance_id']
            assert report['reason']=='idle_not_checked' and report['completed_calls_since_hook']==0
    asyncio.run(run());assert case.sqlstate(store)==before


def test_private_observations_do_not_bill_recovery_but_delivered_diagnostics_do(loc,recovery_store):
    case,store=recovery_store;before=case.sqlstate(store)['durable']
    async def run():
        async with session(loc) as client:
            req=case.request(store);req.pop('episode_id')
            wire=await client.call_tool('memory_discover',{'project_root':str(store.root),'request':req})
            out=decoded(wire);assert out['ok'],out
            assert out['data']['memory_health']['identity_exact'] is False
            assert not out['data']['memory_health']['continuous_monitoring']
            assert case.ledger(store)['charged_bytes']==len(wire.content[0].text.encode())+600
            assert case.ledger(store)['reserved_bytes']==0
    asyncio.run(run());assert case.sqlstate(store)['durable']==before


def test_current_plugin_path_and_installed_code_fingerprint_are_observed_from_cli(loc,real_store):
    case,store=real_store;plugin=loc.home/'plugin';manifest=plugin/'.claude-plugin/plugin.json'
    manifest.parent.mkdir(parents=True);manifest.write_text(json.dumps({'name':'probe','version':'6.5.0'}))
    query=request(**{**store.identity2,'host_session_key':'cowork:fixture'},observation_scope='project')
    async def run():
        async with session(loc,extra_args=['--plugin-root',str(plugin)]) as client:
            first=decoded(await client.call_tool('memory_health_status',{'project_root':str(store.root),'request':query}))
            assert first['ok'],first
            components=first['data']['fingerprint']['components']
            assert components['plugin_version']=='6.5.0' and components['transport_code_complete']
            assert components['transport_code_sha256']
            manifest.write_text(json.dumps({'name':'probe','version':'6.5.1'}))
            second=decoded(await client.call_tool('memory_health_status',{'project_root':str(store.root),'request':query}))
            assert second['ok'],second
            # The evidence the change decision used, so a failure on another system explains itself.
            evidence={'first':first['data']['fingerprint']['sha256'],'second':second['data']['fingerprint']['sha256'],
                      'previous':second['data'].get('previous_fingerprints'),
                      'linked':second['data'].get('linked_hook_fingerprints'),
                      'health':{k:second['data']['server_health'].get(k) for k in ('state','reason','completed_calls_since_hook',
                                'settled_calls_since_hook','fingerprint_changed')}}
            assert second['data']['server_health']['fingerprint_changed'],evidence
            assert second['data']['server_health']['state']=='reverify_required',evidence
    asyncio.run(run())


def test_older_engine_keeps_its_original_capability_contract(loc):
    root=fake_project(loc,'older');observer=CoworkHealth()
    out=asyncio.run(Dispatcher(loc.state_file,observer=observer).call(str(root),'discover',request()))
    assert out['ok'] and out['data']['capabilities']==[]
    assert observer.status()['completed_project_calls']==1 and observer.status()['tracked_roots']==0


def test_observer_unavailability_is_reported_without_failing_the_health_read(loc,real_store,monkeypatch):
    case,store=real_store;before=case.sqlstate(store);observer=CoworkHealth()
    async def unavailable(*args):return {'available':False,'reason':'health_read_unavailable'}
    monkeypatch.setattr(observer,'snapshot',unavailable)
    out=asyncio.run(Dispatcher(loc.state_file,observer=observer).call(str(store.root),'health_status',
        request(**{**store.identity2,'host_session_key':'cowork:fixture'},observation_scope='project')))
    assert out['ok'] and out['data']['server_health']['reason']=='health_read_unavailable'
    assert not out['data']['server_health']['available']
    assert out['data']['automatic_checkpointing']=='unverified'
    assert before==case.sqlstate(store)


@pytest.mark.parametrize('phase',['begin','complete'])
def test_observer_failure_cannot_replace_a_known_receipt(loc,phase):
    receipt='RCPT-'+str(uuid.uuid4())
    body='def execute_v61(*a,**k):\n return {"ok":True,"durable_committed":True,"receipt_id":'+repr(receipt)+'}\n'
    root=fake_project(loc,'committed',body)
    class Broken:
        async def begin(self,*args):
            if phase=='begin':raise RuntimeError('fixture diagnostic failure')
            return {'fingerprint_sha256':None}
        def complete(self,*args):raise RuntimeError('fixture diagnostic failure')
    router=Dispatcher(loc.state_file,observer=Broken())
    out=asyncio.run(router.call(str(root),'commit_memory',request(operation_id=str(uuid.uuid4()))))
    assert out['ok'] and out['receipt_id']==receipt and out['durable_committed']
    assert router.observer_failures==1


def test_cancellation_during_a_probe_releases_the_slot_and_snapshot(loc,monkeypatch):
    root=fake_project(loc,'cancelled');observer=CoworkHealth()
    async def run():
        started=asyncio.Event()
        async def delayed(*args):started.set();await asyncio.sleep(60)
        monkeypatch.setattr(observer,'snapshot',delayed)
        router=Dispatcher(loc.state_file,observer=observer,concurrency=1)
        pending=asyncio.create_task(router.call(str(root),'discover',request()))
        await asyncio.wait_for(started.wait(),5);pending.cancel()
        with pytest.raises(asyncio.CancelledError):await pending
        assert not router.gate.locked()
        assert observer.status()['completed_project_calls']==0
        assert not observer.health.monitor._sessions
    asyncio.run(run());assert not list((loc.data/'cowork-runtime').iterdir())


def test_four_concurrent_mcp_calls_do_not_reenter_the_dispatch_semaphore(loc,real_store):
    case,store=real_store;before=case.sqlstate(store)
    async def run():
        async with session(loc) as client:
            results=await asyncio.wait_for(asyncio.gather(*[
                client.call_tool('memory_health_status',{'project_root':str(store.root),
                    'request':request(**{**store.identity2,'host_session_key':'cowork:fixture'},observation_scope='project')})
                for _ in range(4)]),20)
            assert all(decoded(out)['ok'] for out in results)
            status=decoded(await client.call_tool('memory_connection_status',{}))
            assert status['health_monitor']['completed_project_calls']==4
    asyncio.run(run());assert case.sqlstate(store)==before


def test_probe_timeout_does_not_cancel_or_repeat_the_requested_operation(loc,monkeypatch):
    import project_memory_cowork_health as health
    monkeypatch.setattr(health,'PROBE_TIMEOUT_SECONDS',.02)
    root=fake_project(loc,'probe-timeout');scripts=root/'project_memory/scripts'
    for name in REQUIRED:(scripts/name).write_text('# fixture admission marker\n')
    state=read_json(loc.state_file);remember_project(state,root,'cowork');write_json(loc.state_file,state)
    observer=CoworkHealth();router=Dispatcher(loc.state_file,observer=observer);calls=[];cancelled=[]
    expected={'ok':True,'receipt_id':'RCPT-kept','durable_committed':True}
    async def invoked(raw,req):
        envelope=json.loads(raw);calls.append(envelope['operation'])
        if envelope.get('diagnostic'):
            try:await asyncio.sleep(60)
            finally:cancelled.append(True)
        return expected
    monkeypatch.setattr(router,'_invoke',invoked)
    out=asyncio.run(router.call(str(root),'commit_memory',request(operation_id=str(uuid.uuid4()))))
    assert out==expected and calls==['discover','commit_memory'] and cancelled==[True]
    assert not observer.health.monitor._sessions


@pytest.mark.parametrize('field',['recovery_internal','diagnostic','health_report'])
def test_model_json_cannot_request_private_accounting_capabilities(loc,real_store,field):
    case,store=real_store;before=case.sqlstate(store)
    out=asyncio.run(Dispatcher(loc.state_file,observer=CoworkHealth()).call(str(store.root),'health_status',
        request(**{**store.identity2,'host_session_key':'cowork:fixture'},**{field:True})))
    assert not out['ok'] and out['error']['code']=='VALIDATION_ERROR'
    assert case.sqlstate(store)==before


@pytest.mark.parametrize('operation',['checkpoint_task','commit_memory','hook_event'])
def test_private_probe_flag_is_restricted_to_read_only_operations(operation):
    envelope={'format':1,'registry':'unused','project_root':'unused','snapshot':'unused','version':'6.5.0',
        'registry_sha256':'a'*64,'files_sha256':'b'*64,'operation':operation,'request':request(),'diagnostic':True}
    out=json.loads(execute(envelope))
    assert not out['ok'] and out['error']['code']=='REQUEST_INVALID' and out['commit_state']=='not_committed'


def test_fingerprint_change_during_operation_downgrades_only_the_transport_report(monkeypatch):
    import memory_v65_adapter_cowork as adapter
    monkeypatch.setattr(adapter,'current',lambda root:{'fingerprint':{'sha256':'b'*64}})
    original={'ok':True,'receipt_id':'RCPT-kept','durable_committed':True,
              'data':{'observed_host':'cowork','fingerprint':{'sha256':'b'*64}}}
    envelope={'operation':'health_status','request':request(),
              'health_report':{'fingerprint_sha256':'a'*64,'report':{'state':'unverified'}}}
    callback,_=health_finalizer(envelope,SimpleNamespace(root=Path('/unused')))
    out=callback(copy.deepcopy(original),maximum_bytes=4096)
    assert out['receipt_id']==original['receipt_id'] and out['durable_committed']
    assert out['data']['server_health']['reason']=='integration_changed_during_call'
    assert out['data']['automatic_checkpointing']=='unverified'
    assert out['data']['fingerprint']==original['data']['fingerprint']


def test_health_for_another_host_is_not_overwritten_by_cowork_transport():
    original={'ok':True,'data':{'observed_host':'codex','automatic_checkpointing':'unverified'}}
    envelope={'operation':'health_status','request':request(),
              'health_report':{'fingerprint_sha256':'a'*64,'report':{'state':'unavailable'}}}
    callback,_=health_finalizer(envelope,SimpleNamespace(root=Path('/unused')))
    assert callback(original)==original
