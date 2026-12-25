# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import copy
from pathlib import Path
import pytest
from pmsetup import engine, system, integrations
from pmsetup.engine import Engine
from pmsetup.ownership import Ownership
from pmsetup.system import write_json, read_json, digest, SetupError
from pmsetup.integrations import install_integration, integration_current
from pmsetup.readiness import acceptance_identity, acceptance_reusable


@pytest.mark.parametrize('host',['codex','claude-code','cowork'])
@pytest.mark.parametrize('target_os',['Darwin','Windows'])
def test_healthy_integration_is_reused_without_touching_files_or_losing_host_status(loc,host,target_os):
    loc.system=target_os
    state={};owner=Ownership(loc.data,state)
    state['integrations'][host]=install_integration(loc,host,owner)
    state['integrations'][host].update(hooks='observed',next='Existing host check remains recorded.')
    before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in loc.home.rglob('*') if p.is_file()}
    result=install_integration(loc,host,owner)
    assert result['reused'] and result['hooks']=='observed'
    assert before=={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in before}
    assert integration_current(loc,host,state)


@pytest.mark.parametrize('target_os',['Darwin','Windows'])
@pytest.mark.parametrize('old_version,new_version',[('6.3.7','6.4.2'),('6.3.8','6.4.2'),('6.4.0','6.4.2'),('6.4.2','6.5.0'),('6.4.2','7.0.0')])
def test_new_version_replaces_its_exact_hooks_without_duplicates_and_keeps_old_runtime(loc,monkeypatch,target_os,old_version,new_version):
    loc.system=target_os
    monkeypatch.setattr(system,'VERSION',old_version)
    monkeypatch.setattr(integrations,'VERSION',old_version)
    state={};owner=Ownership(loc.data,state)
    old=loc.release;old.mkdir(parents=True);(old/'keep.txt').write_text('Previous runtime retained')
    state['integrations']['codex']=install_integration(loc,'codex',owner)
    previous=copy.deepcopy(state['hooks']['codex']['entries'])
    monkeypatch.setattr(system,'VERSION',new_version)
    monkeypatch.setattr(integrations,'VERSION',new_version)
    state['integrations']['codex']=install_integration(loc,'codex',owner)
    assert not state['integrations']['codex']['reused']
    doc=read_json(loc.home/'.codex/hooks.json')
    for event,entries in state['hooks']['codex']['entries'].items():
        assert all(doc['hooks'][event].count(entry)==1 for entry in entries)
        assert all(entry not in doc['hooks'][event] for entry in previous[event])
    assert (old/'keep.txt').read_text()=='Previous runtime retained'


def test_older_installer_refuses_before_changing_state(loc):
    write_json(loc.state_file,{'format':2,'product_version':'99.0.0'})   # a later version than this Setup's
    before=loc.state_file.read_bytes()
    with pytest.raises(SetupError) as error:Engine(loc)
    assert error.value.code=='DOWNGRADE_REFUSED'
    assert loc.state_file.read_bytes()==before


def test_failed_newer_setup_cannot_be_resumed_by_an_older_installer(loc,monkeypatch):
    from pmsetup import VERSION
    from pmsetup.readiness import check_installer_version
    write_json(loc.state_file,{'format':2,'product_version':'6.3.1','integrations':{},'files':{},'hooks':{}})
    setup=Engine(loc)
    def fail(*args,**kwargs):raise SetupError('TEST_INTERRUPTION','Fixture failure before setup')
    monkeypatch.setattr(setup,'preflight',fail)
    with pytest.raises(SetupError):setup.install(['codex'],semantic=False)
    saved=read_json(loc.state_file)
    assert saved['product_version']==VERSION and saved['operation']['state']=='needs_attention'
    assert not saved['integrations']
    with pytest.raises(SetupError):check_installer_version(saved,'6.3.1')


def test_old_state_format_is_adopted_without_writing_during_inspection(loc):
    write_json(loc.state_file,{'format':1,'product_version':'6.3.0','integrations':{},'files':{},'hooks':{}})
    before=loc.state_file.read_bytes();setup=Engine(loc)
    assert setup.state['format']==2
    assert loc.state_file.read_bytes()==before


def test_test_evidence_reuse_requires_same_engine_runtime_runner_and_complete_report(loc):
    runtime=loc.release/'python';runtime.mkdir(parents=True)
    (runtime/'test-runtime.py').write_text('verified runtime')
    runner=loc.release/'app/core_acceptance.py';runner.parent.mkdir();runner.write_text('test runner')
    manifest={'payloads':{loc.platform_key:{'sha256':'a'*64}},'engine_acceptance_methods':107}
    identity=acceptance_identity(loc,manifest)
    report=loc.data/'diagnostics/test/RESULT.json'
    write_json(report,{'successful':True,'methods':107,'failure_reports':0,'error_reports':0,'skipped':0})
    previous={'successful':True,'identity':identity,'report':str(report),'report_sha256':digest(report)}
    assert acceptance_reusable(loc,previous,identity)
    (runtime/'test-runtime.py').write_text('changed runtime')
    assert not acceptance_reusable(loc,previous,acceptance_identity(loc,manifest))
    (runtime/'test-runtime.py').write_text('verified runtime')
    report.write_text('{}')
    assert not acceptance_reusable(loc,previous,identity)


def test_existing_model_is_verified_without_pulling_or_reinstalling_ollama(loc,monkeypatch):
    setup=Engine(loc);calls=[]
    monkeypatch.setattr(engine,'ollama_request',lambda endpoint,route,**kw: {'models':[{'name':engine.MODEL}]} if route=='tags' else {'version':'existing'})
    monkeypatch.setattr(setup,'verify_local_search',lambda: calls.append('verify') or {'status':'verified'})
    monkeypatch.setattr(engine,'pull_model',lambda *args: pytest.fail('Existing model was downloaded again'))
    monkeypatch.setattr(engine,'download',lambda *args: pytest.fail('Existing Ollama was downloaded again'))
    monkeypatch.setattr(setup,'start_ollama',lambda *args: pytest.fail('Running Ollama was restarted'))
    setup.semantic_search()
    assert calls==['verify']
    assert setup.state['search_startup']['status']=='existing_ollama_preserved'


def test_edited_previous_hook_blocks_update_without_adding_a_duplicate(loc,monkeypatch):
    state={};owner=Ownership(loc.data,state)
    state['integrations']['codex']=install_integration(loc,'codex',owner)
    path=loc.home/'.codex/hooks.json';doc=read_json(path)
    doc['hooks']['SessionStart'][0]['hooks'][0]['timeout']=99;write_json(path,doc)
    before=path.read_bytes()
    monkeypatch.setattr(system,'VERSION','6.4.2')
    with pytest.raises(SetupError) as error:install_integration(loc,'codex',owner)
    assert error.value.code=='LOCAL_HOOK_CHANGES'
    assert path.read_bytes()==before


def test_interrupted_hook_update_reuses_its_journal_without_duplicates(loc,monkeypatch):
    from pmsetup import ownership
    monkeypatch.setattr(system,'VERSION','6.4.0')
    state={};owner=Ownership(loc.data,state)
    state['integrations']['codex']=install_integration(loc,'codex',owner)
    path=loc.home/'.codex/hooks.json'
    monkeypatch.setattr(system,'VERSION','6.4.2')
    original=ownership.write_json;failed=[]
    def interrupted(destination,value):
        if destination==path and not failed:
            failed.append(True);raise OSError('Fixture interruption before hook publication')
        return original(destination,value)
    monkeypatch.setattr(ownership,'write_json',interrupted)
    with pytest.raises(OSError):install_integration(loc,'codex',owner)
    assert state['hooks']['codex']['pending']
    install_integration(loc,'codex',owner)
    assert not state['hooks']['codex'].get('pending')
    assert all(len(items)==1 for items in read_json(path)['hooks'].values())


def test_exact_existing_project_needs_no_reinstallation_or_new_backup(package,tmp_path,private_python):
    from activate import activate
    project=tmp_path/'existing-project';project.mkdir()
    first=activate(package,project,private_python,'codex',apply=True)
    assert first['state']=='installed'
    source={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in project.rglob('*') if p.is_file()
            and not any(part in {'runtime','__pycache__'} for part in p.parts)
            and p.suffix not in {'.sqlite','.sqlite-wal','.sqlite-shm'} and not p.name.endswith('.io.lock')}
    audits=list((project/'project_memory/upgrade-audits').iterdir())
    again=activate(package,project,private_python,'codex',apply=True)
    assert again['state']=='already_current' and not again['files_changed']
    assert audits==list((project/'project_memory/upgrade-audits').iterdir())
    assert all(p.read_bytes()==value and p.stat().st_mtime_ns==stamp for p,(value,stamp) in source.items())


def test_project_with_newer_engine_refuses_downgrade(package,tmp_path,private_python):
    from activate import activate
    from pmsetup import ENGINE_VERSION
    project=tmp_path/'future-engine';project.mkdir()
    activate(package,project,private_python,'codex',apply=True)
    helper=project/'project_memory/scripts/memory_v62.py'
    helper.write_text(helper.read_text().replace("VERSION = '"+ENGINE_VERSION+"'","VERSION = '99.0.0'"))
    before=helper.read_bytes()
    with pytest.raises(ValueError,match='newer Project Memory engine'):
        activate(package,project,private_python,'codex',apply=True,quiesced=True)
    assert helper.read_bytes()==before


@pytest.mark.parametrize('operation',['install','uninstall'])
def test_previously_open_setup_window_cannot_overwrite_a_later_version(loc,operation):
    stale=Engine(loc)
    write_json(loc.state_file,{'format':2,'product_version':'99.0.0','integrations':{}})
    before=loc.state_file.read_bytes()
    with pytest.raises(SetupError) as error:
        getattr(stale,operation)(['codex'])
    assert error.value.code=='DOWNGRADE_REFUSED'
    assert loc.state_file.read_bytes()==before


def test_previously_open_setup_window_preserves_later_integration_changes(loc,monkeypatch):
    stale=Engine(loc)
    fresh=copy.deepcopy(stale.state)
    fresh['integrations']['claude-code']={'status':'installed','hooks':'observed','next':'Existing connection'}
    write_json(loc.state_file,fresh)
    monkeypatch.setattr(stale,'preflight',lambda *args,**kw:None)
    monkeypatch.setattr(stale,'prepare_release',lambda:loc.bundle)
    monkeypatch.setattr(stale,'acceptance',lambda package:None)
    result=stale.install(['codex'],semantic=False)
    assert result['integrations']['claude-code']==fresh['integrations']['claude-code']


@pytest.mark.parametrize('new_version',['6.3.2','6.4.2','7.0.0'])
@pytest.mark.parametrize('prefix',['','Ħaż-Żebbuġ\n'])
def test_future_upgrader_can_recognize_previous_managed_block(package,new_version,prefix):
    from activate import load
    updater=load('future_version_block_fixture',package/'UPGRADE.py')
    updater.VERSION=new_version
    text=prefix+'# BEGIN PROJECT MEMORY 6.3.1\nexisting managed settings\n# END PROJECT MEMORY 6.3.1'
    assert updater.managed_span(text)==(len(prefix),len(text))
