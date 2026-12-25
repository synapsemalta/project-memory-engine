# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Isolated worker transport and real disposable API2 stores; no native proof."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import shutil
import sys
import uuid
import pytest
from pmsetup.project_links import remember_project
from pmsetup.system import read_json,write_json

from fixture_paths import APPLICATION_ROOT,engine_root
ROOT=APPLICATION_ROOT.parent
PLUGIN=APPLICATION_ROOT/'cowork-server';sys.path.insert(0,str(PLUGIN))
SCRIPTS=engine_root()/'codex-skills-folder/project-memory/scripts'
RELEASE_TESTS=engine_root()/'release-tests'
from project_memory_cowork_dispatch import Dispatcher
import project_memory_cowork_protocol as protocol


def request(**kw):return {'api_version':2,'request_id':str(uuid.uuid4()),**kw}


def fake_project(loc,name,body=None):
    root=loc.home/name;scripts=root/'project_memory/scripts';scripts.mkdir(parents=True)
    (scripts/'memory_v62.py').write_text("VERSION='6.4.2'\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION=2,8,3\n")
    for helper in ('memory_v61.py','memory_v61_adapter.py'):(scripts/helper).write_text('# fixture module\n')
    (scripts/'memory_db.py').write_text(body or ('def execute_v61(db,operation,request,**kwargs):\n'
        ' return {"ok":True,"request_id":request["request_id"],"data":{"engine":'+repr(name)+',"operation":operation,"direct_io":kwargs["direct_io"],"capabilities":list(kwargs["adapter_capabilities"])}}\n'))
    state=read_json(loc.state_file);remember_project(state,root,'cowork');write_json(loc.state_file,state)
    return root


def call(loc,root,operation='discover',req=None,**kwargs):
    return asyncio.run(Dispatcher(loc.state_file,**kwargs).call(str(root),operation,request() if req is None else req))


def test_multiple_projects_use_their_own_engine_in_separate_processes(loc):
    one=fake_project(loc,'one');two=fake_project(loc,'two')
    async def both():
        router=Dispatcher(loc.state_file)
        return await asyncio.gather(router.call(str(one),'discover',request()),router.call(str(two),'discover',request()))
    first,second=asyncio.run(both())
    assert first['ok'] and second['ok'] and first['data']['engine']=='one' and second['data']['engine']=='two'
    assert first['data']['direct_io'] is True and first['data']['capabilities']==[]
    assert not list((loc.data/'cowork-runtime').iterdir())


@pytest.mark.parametrize('req',[{}, {'api_version':1,'request_id':str(uuid.uuid4())},
    {'api_version':True,'request_id':str(uuid.uuid4())},{'api_version':2,'request_id':'bad'},
    {'api_version':2,'request_id':str(uuid.uuid4()),'operation_id':'new-on-retry'}])
def test_invalid_or_legacy_request_never_starts_an_engine(loc,req):
    # 6.6.4: reads may leave out api_version and request_id (the connector fills
    # them in), so the refusal is checked on an operation that saves.
    root=fake_project(loc,'one');before=loc.state_file.read_bytes()
    result=call(loc,root,operation='commit_memory',req=req)
    assert result['error']['code']=='REQUEST_INVALID' and result['commit_state']=='not_committed'
    assert loc.state_file.read_bytes()==before and not (loc.data/'cowork-runtime').exists()


def test_unactivated_root_is_refused_before_worker_execution(loc):
    fake_project(loc,'one');result=call(loc,loc.home/'unknown')
    assert result['error']['code']=='ROOT_NOT_ACTIVATED' and result['commit_state']=='not_committed'


def test_engine_stdout_cannot_corrupt_the_protocol(loc):
    body='print("SECRET import output")\nimport sys\ndef execute_v61(db,operation,request,**kw):\n print("SECRET runtime output",file=sys.stderr)\n return {"ok":True,"data":{"kept":True}}\n'
    result=call(loc,fake_project(loc,'one',body))
    assert result=={'ok':True,'data':{'kept':True}} and 'SECRET' not in json.dumps(result)


def test_lost_worker_result_keeps_original_operation_and_unknown_commit(loc):
    root=fake_project(loc,'one','import os\ndef execute_v61(*args,**kwargs):os._exit(7)\n')
    req=request(operation_id=str(uuid.uuid4()));result=call(loc,root,req=req)
    assert result['error']['code']=='WORKER_EXITED' and result['commit_state']=='unknown'
    assert result['operation_id']==req['operation_id'] and result['durable_committed'] is None
    assert result['error']['retry_action']=='inspect_same_operation'
    assert not list((loc.data/'cowork-runtime').iterdir())


def test_worker_import_failure_does_not_echo_exception_values(loc):
    root=fake_project(loc,'one','raise RuntimeError("SECRET-token")\n')
    result=call(loc,root)
    assert result['commit_state']=='unknown' and 'SECRET' not in json.dumps(result)


def test_oversized_reply_retains_committed_receipt_for_inspection(loc):
    receipt='RCPT-'+str(uuid.uuid4())
    body='def execute_v61(db,operation,request,**kw):\n return {"ok":True,"commit_state":"committed","durable_committed":True,"continuity_committed":False,"receipt_id":'+repr(receipt)+',"data":{"oversized":"x"*2200000}}\n'
    req=request(operation_id=str(uuid.uuid4()));result=call(loc,fake_project(loc,'one',body),req=req)
    assert not result['ok'] and result['receipt_id']==receipt and result['durable_committed']
    assert result['commit_state']=='committed' and result['operation_id']==req['operation_id']
    assert result['data']['mutation_ready'] is False


def test_cleanup_failure_cannot_replace_a_known_committed_receipt(loc,monkeypatch):
    root=fake_project(loc,'one');router=Dispatcher(loc.state_file);snapshot=router.registry.snapshot
    @contextlib.contextmanager
    def broken_cleanup(selected):
        with snapshot(selected) as value:yield value
        raise OSError('fixture cleanup failure')
    monkeypatch.setattr(router.registry,'snapshot',broken_cleanup)
    expected={'ok':True,'commit_state':'committed','receipt_id':'RCPT-fixture'}
    async def invoked(raw,req):return expected
    monkeypatch.setattr(router,'_invoke',invoked)
    result=asyncio.run(router.call(str(root),'discover',request()))
    assert result==expected and router.cleanup_failures==1


def test_cancellation_stops_the_owned_worker_and_cleans_its_snapshot(loc):
    marker=loc.home/'started'
    root=fake_project(loc,'one','import time\nfrom pathlib import Path\ndef execute_v61(*args,**kw):\n Path('+repr(str(marker))+').touch()\n time.sleep(60)\n return {"ok":True}\n')
    async def cancelled():
        router=Dispatcher(loc.state_file);task=asyncio.create_task(router.call(str(root),'discover',request()))
        for _ in range(400):
            if marker.exists():break
            await asyncio.sleep(.01)
        assert marker.exists();task.cancel()
        with pytest.raises(asyncio.CancelledError):await task
    asyncio.run(cancelled())
    assert not list((loc.data/'cowork-runtime').iterdir())


def test_repeated_raw_cancellation_cannot_abandon_worker_cleanup(loc):
    import psutil
    marker=loc.home/'worker-pid'
    body=('import os,signal,time\nfrom pathlib import Path\ndef execute_v61(*args,**kw):\n'
        ' if os.name!="nt":signal.signal(signal.SIGTERM,signal.SIG_IGN)\n'
        ' Path('+repr(str(marker))+').write_text(str(os.getpid()))\n'
        ' time.sleep(60)\n return {"ok":True}\n')
    root=fake_project(loc,'one',body)
    async def cancelled():
        child=None
        try:
            task=asyncio.create_task(Dispatcher(loc.state_file).call(str(root),'discover',request()))
            for _ in range(400):
                if marker.exists():break
                await asyncio.sleep(.01)
            assert marker.exists();child=psutil.Process(int(marker.read_text()));task.cancel()
            await asyncio.sleep(.05);task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
            assert not child.is_running()
        finally:
            if child is not None and child.is_running():
                child.kill()
                try:child.wait(timeout=5)
                except psutil.TimeoutExpired:pass
    asyncio.run(cancelled())
    assert not list((loc.data/'cowork-runtime').iterdir())


@contextlib.contextmanager
def registered_store(loc,kind):
    sys.path.insert(0,str(RELEASE_TESTS));sys.path.insert(0,str(SCRIPTS))
    case=None
    try:
        if kind=='recovery':
            import test_v650_recovery_package as cases
            case=cases.RecoveryPackageTests();store=case.seeded_recovery()
        elif kind=='seeded':
            import test_v620_m2_context_05c as cases
            case=cases.Context05CTests();store=case.seeded()
        else:
            import test_v620_m2_full_recovery as cases
            case=cases.FullRecoveryTests();store=case.fresh_captured('local-direct')
        helpers=store.root/'project_memory/scripts';helpers.mkdir(exist_ok=True)
        for source in SCRIPTS.glob('*.py'):shutil.copy2(source,helpers/source.name)
        for name in ('handoff_qualification.json','handoff_numerical_policy.json'):
            if (SCRIPTS/name).is_file():shutil.copy2(SCRIPTS/name,helpers/name)
        state={};remember_project(state,store.root,'cowork');write_json(loc.state_file,state)
        yield case,store
    finally:
        if case is not None:case.doCleanups()
        sys.path.remove(str(SCRIPTS));sys.path.remove(str(RELEASE_TESTS))


@pytest.fixture
def real_store(loc):
    with registered_store(loc,'captured') as value:yield value


@pytest.fixture
def seeded_store(loc):
    with registered_store(loc,'seeded') as value:yield value


@pytest.fixture
def recovery_store(loc):
    with registered_store(loc,'recovery') as value:yield value


def test_real_api2_discovery_and_protected_prepare_keep_existing_guards(loc,real_store):
    case,store=real_store
    result=call(loc,store.root)
    assert result['ok'] and result['data']['stores']['durable']['pm_project_id']==store.identity['project_id']
    before=case.sqlstate(store)
    req=case.prepare_request(store);req['input_mode']='current_request'
    result=call(loc,store.root,'prepare_context',req)
    assert not result['ok'] and not result['data']['mutation_ready']
    assert result['error']['code']=='CURRENT_REQUEST_CAPTURE_REQUIRED'
    assert before==case.sqlstate(store)


def test_real_provisional_checkpoint_replay_and_readback_across_workers(loc,real_store):
    case,store=real_store;req=case.checkpoint_request(store)
    saved=call(loc,store.root,'checkpoint_task',req)
    assert saved['ok'],saved
    assert saved['continuity_committed'] and not saved['durable_committed']
    again=call(loc,store.root,'checkpoint_task',{**req,'request_id':str(uuid.uuid4())})
    assert again['ok'] and again['receipt_id']==saved['receipt_id'] and again['replayed']
    resumed=call(loc,store.root,'resume_task',case.resume_request(store))
    assert resumed['data']['checkpoint']['checkpoint_id']==saved['data']['checkpoint_id']
    assert resumed['data']['checkpoint']['payload_sha256']==saved['data']['payload_sha256']
    assert not resumed['data']['mutation_ready'] and not resumed['data']['current_input_confirmed']
