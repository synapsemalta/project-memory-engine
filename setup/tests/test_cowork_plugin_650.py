# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Installer-generated plugin bytes and local launch; no Claude import proof."""
import asyncio
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile
import pytest
from pmsetup import APPLICATION_FILES,COWORK_SERVER_FILES,COWORK_BRIDGE_FILES
from pmsetup.cowork_plugin import package,configuration,instructions,BOOTSTRAP
from pmsetup.integrations import integration_plan,install_integration,activation_prompt
from pmsetup.ownership import Ownership
from pmsetup.system import SetupError,digest,read_json
from test_cowork_dispatch_650 import ROOT,SCRIPTS,fake_project,seeded_store,request
from test_cowork_mcp_650 import decoded
from fixture_paths import engine_root


def unpack(loc):
    root=loc.home/'unpacked-plugin'
    with zipfile.ZipFile(io.BytesIO(package(loc))) as archive:archive.extractall(root)
    return root


@pytest.mark.parametrize('system',['Darwin','Windows'])
def test_generated_plugin_is_deterministic_and_contains_exact_connectors_only(loc,system):
    loc.system=system;first=integration_plan(loc,'cowork');second=integration_plan(loc,'cowork')
    assert first['content']==second['content'] and first['hooks'] is None
    assert not loc.data.exists()
    with zipfile.ZipFile(io.BytesIO(first['content'])) as archive:
        names=set(archive.namelist())
        expected={'.claude-plugin/plugin.json','.mcp.json','README.md','skills/project-memory/SKILL.md'}
        expected.update('mcp-host/'+p for p in COWORK_SERVER_FILES)
        expected.update('mcp-bridge/'+p for p in COWORK_BRIDGE_FILES)
        assert names==expected
        assert not any(name.endswith(('.sqlite','.bak')) or name.startswith('hooks/') for name in names)
        config=json.loads(archive.read('.mcp.json'));servers=config['mcpServers']
        # 6.6.6 (W21): the bridge runs with Setup's private Python, not uvx (the engine's own
        # legacy plugin config keeps uvx); the bridge file itself is the engine's, byte for byte.
        bridge=servers['project-memory-embed-bridge']
        # 6.6.8 (F56): on a Mac both start the stable launcher in Setup's data folder, not a release folder.
        command=str(loc.data/'bin/project-memory-python.sh') if system=='Darwin' else str(loc.interpreter)
        assert bridge=={'type':'stdio','command':command,
                        'args':['-I','-B','${CLAUDE_PLUGIN_ROOT}/mcp-bridge/project_memory_bridge.py'],
                        'env':{'PYTHONDONTWRITEBYTECODE':'1'}}
        host=servers['project-memory-cowork-host'];assert host['command']==command
        assert host['args'][-4:]==['--registry-file',str(loc.state_file),'--plugin-root','${CLAUDE_PLUGIN_ROOT}']
        assert host['env']=={'MEMORY_DIRECT_IO':'1','PYTHONDONTWRITEBYTECODE':'1'}
        assert 'uvx' not in host['args']
        for name in COWORK_SERVER_FILES:assert archive.read('mcp-host/'+name)==(loc.bundle/'cowork-server'/name).read_bytes()
        manifest=json.loads(archive.read('mcp-host/ADAPTER-MANIFEST.json'))
        assert manifest['host']=='cowork' and manifest['capability_grants']==[]
        assert manifest['current_native_qualification'] is False
        for name,expected_hash in manifest['source_bindings'].items():
            assert hashlib.sha256(archive.read('mcp-host/'+name)).hexdigest()==expected_hash
        for name in COWORK_BRIDGE_FILES:
            original=engine_root()/'claude-plugin-folder/project-memory/mcp-bridge'/name
            assert archive.read('mcp-bridge/'+name)==original.read_bytes()


def test_all_plugin_assets_are_in_release_and_frozen_app_inventories(loc):
    expected={'cowork-server/'+p for p in COWORK_SERVER_FILES}|{'cowork-bridge/'+p for p in COWORK_BRIDGE_FILES}
    assert expected<=set(APPLICATION_FILES)
    spec=importlib.util.spec_from_file_location('pm650_build_data_test',loc.bundle/'tools/build.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    mappings=dict(module.bundled_data_files())
    for name in expected:assert mappings[loc.bundle/name]==str(Path(name).parent)
    assert mappings[loc.bundle/'docs/USER-GUIDE.md']=='docs'
    assert mappings[loc.bundle/'pmsetup']=='pmsetup'


def test_installer_bootstrap_matches_the_fingerprinted_contract(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from memory_v65_adapter_cowork import COWORK_HOST_BOOTSTRAP
    assert BOOTSTRAP==COWORK_HOST_BOOTSTRAP


def test_missing_required_asset_refuses_before_touching_the_existing_plugin(loc,monkeypatch):
    fake=loc.home/'incomplete-bundle';fake.mkdir();monkeypatch.setattr(loc,'bundle',fake)
    target=loc.data/'plugins/project-memory-cowork.zip';target.parent.mkdir(parents=True);target.write_bytes(b'prior owned artifact')
    before=target.read_bytes()
    with pytest.raises(SetupError) as error:install_integration(loc,'cowork',Ownership(loc.data,{}))
    assert error.value.code=='COWORK_PACKAGE_INCOMPLETE' and target.read_bytes()==before


def test_prompt_does_not_send_native_setup_or_sqlite_commands_into_the_vm(loc):
    skill=instructions(loc);prompt=activation_prompt(loc,'cowork')
    assert 'memory_list_projects' in skill and 'memory_search_saved' in prompt
    assert '--quiesced' not in prompt and 'activate.py' not in prompt
    assert 'no verified' in skill and 'current-turn identity' in skill
    assert 'Cowork may save without asking' in skill and 'current_input_confirmed=false' in skill
    assert 'needs the\nperson\'s approval' in skill or "needs the person's approval" in ' '.join(skill.split())
    assert 'global latest' in prompt and 'confirmation form' in prompt


def test_packaged_launch_reads_actual_disposable_saved_knowledge(loc,seeded_store,monkeypatch):
    case,store=seeded_store;before=case.sqlstate(store)
    # Use the pinned test interpreter as this fixture installation's private
    # interpreter. Execute the resulting manifest's exact command and argv.
    monkeypatch.setattr(type(loc),'interpreter',property(lambda self:Path(sys.executable)))
    if loc.system=='Darwin':
        # 6.6.8 (F56): the Mac plugin starts the launcher Install / update writes.
        from pmsetup.cowork_plugin import launcher_path,launcher_script
        launcher=launcher_path(loc);launcher.parent.mkdir(parents=True);launcher.write_bytes(launcher_script(loc));launcher.chmod(0o700)
    plugin=unpack(loc);entry=json.loads((plugin/'.mcp.json').read_text())['mcpServers']['project-memory-cowork-host']
    async def run():
        from mcp import ClientSession,StdioServerParameters
        from mcp.client.stdio import stdio_client
        args=[value.replace('${CLAUDE_PLUGIN_ROOT}',str(plugin)) for value in entry['args']]
        parameters=StdioServerParameters(command=entry['command'],args=args,env=entry['env'])
        with tempfile.TemporaryFile(mode='w+') as errors:
            async with stdio_client(parameters,errlog=errors) as (incoming,outgoing):
                async with ClientSession(incoming,outgoing) as client:
                    await client.initialize()
                    # 19 since 6.7.0 added memory_note_message (F63); only a native host reaches this line (7.2.1 Mac checks).
                    assert len((await client.list_tools()).tools)==19
                    roots=decoded(await client.call_tool('memory_list_projects',{}))
                    assert roots['roots']==[str(store.root)]
                    found=decoded(await client.call_tool('memory_discover',{'project_root':str(store.root),'request':request()}))
                    worktree=found['data']['registered_worktrees'][0]
                    result=decoded(await client.call_tool('memory_search_saved',{'project_root':str(store.root),
                        'request':request(**store.identity2,worktree_id=worktree['worktree_id'],
                            expected_worktree_sha256=worktree['observation_sha256'],
                            query='Optional exact source used by this workflow',budget={'max_bytes':65536})}))
                    assert result['ok'],result
                    assert 'KNOWLEDGE-A' in {item['id'] for item in result['data']['relevant']}
                    health=decoded(await client.call_tool('memory_health_status',{'project_root':str(store.root),
                        'request':request(**{**store.identity2,'host_session_key':'cowork:fixture'},observation_scope='project')}))
                    assert health['ok'],health
                    assert health['data']['fingerprint']['components']['transport_code_complete']
                    assert health['data']['integration']['core_server_entries_present']
                    assert not health['data']['native_host_qualified']
    asyncio.run(run());assert before==case.sqlstate(store)


def test_release_copy_and_reuse_verify_nested_connector_files(loc,monkeypatch):
    import pmsetup.engine as module
    original=loc.bundle;bundle=loc.home/'fixture-setup-bundle';bundle.mkdir()
    shutil.copytree(original/'pmsetup',bundle/'pmsetup',ignore=shutil.ignore_patterns('__pycache__'))
    for name in APPLICATION_FILES:
        target=bundle/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(original/name,target)
    binary=bundle/'runtime/python'/('python.exe' if loc.system=='Windows' else 'bin/python3')
    binary.parent.mkdir(parents=True);binary.write_text('fixture runtime is never executed')
    archive=bundle/'payloads/fixture.zip';archive.parent.mkdir()
    with zipfile.ZipFile(archive,'w') as z:z.writestr('engine/VERIFY-PACKAGE.py','# fixture verifier never executed\n')
    monkeypatch.setattr(loc,'bundle',bundle)
    engine=module.Engine(loc)
    monkeypatch.setattr(engine,'manifest',lambda:{'payloads':{loc.platform_key:{'file':archive.name,'sha256':digest(archive),'root':'engine'}}})
    monkeypatch.setattr(module,'run',lambda argv,**kw:subprocess.CompletedProcess(argv,0,'',''))
    path=engine.prepare_release();assert path==loc.release/'package/engine'
    marker=read_json(loc.release/'installed-bundle.json')
    for name in APPLICATION_FILES:
        assert (loc.release/'app'/name).read_bytes()==(bundle/name).read_bytes()
        assert marker['application_files'][name]==digest(bundle/name)
    assert engine.prepare_release()==path
    changed=loc.release/'app/cowork-server/project_memory_cowork_server.py';changed.write_text('# changed fixture file\n')
    with pytest.raises(SetupError) as error:engine.prepare_release()
    assert error.value.code=='RELEASE_CHANGED'
