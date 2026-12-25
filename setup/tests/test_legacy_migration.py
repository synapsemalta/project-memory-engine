# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path
import tomllib
import pytest

from pmsetup.engine import Engine
from pmsetup.legacy import (inspect_legacy, project_plan, apply_project_plan, active_project_plugins,
                            local_hook_present, journal_path, disabled_content)
from pmsetup.system import SetupError, atomic_write, read_json, write_json

PLUGIN='project-memory@project-memory-local'


def global_plugin(loc,host,enabled=True):
    p=loc.home/('.codex/config.toml' if host=='codex' else '.claude/settings.json')
    if host=='codex':atomic_write(p,('model = "keep"\n[plugins."'+PLUGIN+'"]\nenabled = '+str(enabled).lower()+'\n').encode())
    else:write_json(p,{'enabledPlugins':{PLUGIN:enabled,'unrelated@tools':True},'custom':'keep'})
    return p


@pytest.mark.parametrize('system',['Darwin','Windows'])
@pytest.mark.parametrize('host',['codex','claude-code'])
def test_pre63_global_plugin_is_kept_and_one_project_is_migrated_with_backup(loc,system,host):
    loc.system=system;global_path=global_plugin(loc,host);before=global_path.read_bytes()
    project=loc.home/'old project';project.mkdir();other=loc.home/'other project';other.mkdir()
    memory=project/'project_memory';memory.mkdir();(memory/'precious.bin').write_bytes(b'existing memory')
    cfg=project/('.codex/config.toml' if host=='codex' else '.claude/settings.json')
    content=('custom = "Ħaż-Żebbuġ"\n[plugins."'+PLUGIN+'"]\nenabled = true # keep comment\nextra = 7\n').encode() if host=='codex' else b'{"custom":"keep","enabledPlugins":{"project-memory@project-memory-local":true,"other@tools":true}}'
    atomic_write(cfg,content)
    setup=Engine(loc);setup.check_existing_integrations([host])
    assert not loc.state_file.exists() and global_path.read_bytes()==before
    plan=project_plan(loc,project,host);assert plan['changes'] and cfg.read_bytes()==content
    result=apply_project_plan(loc,project,host,plan)
    assert result['state']=='project_override_saved' and not result['global_settings_changed']
    assert global_path.read_bytes()==before and active_project_plugins(loc,other,host)==[PLUGIN]
    assert active_project_plugins(loc,project,host)==[]
    saved=read_json(Path(result['journal']));assert Path(saved['changes'][0]['backup']).read_bytes()==content
    assert (memory/'precious.bin').read_bytes()==b'existing memory'
    current=cfg.read_bytes();stamp=cfg.stat().st_mtime_ns
    assert apply_project_plan(loc,project,host,project_plan(loc,project,host))['state']=='unchanged'
    assert cfg.read_bytes()==current and cfg.stat().st_mtime_ns==stamp
    doc=tomllib.loads(current.decode()) if host=='codex' else json.loads(current)
    assert doc['custom'] in ('Ħaż-Żebbuġ','keep')
    if host=='codex':assert '# keep comment' in current.decode() and doc['plugins'][PLUGIN]['extra']==7
    else:assert doc['enabledPlugins']['other@tools'] is True


@pytest.mark.parametrize('host',['codex','claude-code'])
def test_fresh_machine_has_no_plugin_changes_or_setup_writes(loc,host):
    p=loc.home/'new project';p.mkdir()
    assert inspect_legacy(loc,[host])==[]
    assert not project_plan(loc,p,host)['changes']
    assert not list(p.iterdir()) and not loc.state_file.exists()


def test_already_disabled_codex_project_is_preserved_even_with_global_enabled(loc):
    global_plugin(loc,'codex');project=loc.home/'project';project.mkdir()
    p=project/'.codex/config.toml';atomic_write(p,('[plugins."'+PLUGIN+'"]\nenabled = false\n').encode())
    before=(p.read_bytes(),p.stat().st_mtime_ns)
    assert not project_plan(loc,project,'codex')['changes']
    assert before==(p.read_bytes(),p.stat().st_mtime_ns)


def test_claude_local_enabled_override_is_included_without_touching_user_scope(loc):
    global_path=global_plugin(loc,'claude-code');before=global_path.read_bytes()
    project=loc.home/'project';project.mkdir()
    write_json(project/'.claude/settings.json',{'enabledPlugins':{PLUGIN:False}})
    path=project/'.claude/settings.local.json';write_json(path,{'enabledPlugins':{PLUGIN:True},'user-setting':'keep'})
    plan=project_plan(loc,project,'claude-code');assert [c['path'] for c in plan['changes']]==[str(path)]
    apply_project_plan(loc,project,'claude-code',plan)
    assert global_path.read_bytes()==before and not active_project_plugins(loc,project,'claude-code')
    assert read_json(path)['user-setting']=='keep'


def test_inline_codex_plugin_table_refuses_before_any_configuration_write(loc):
    global_plugin(loc,'codex');project=loc.home/'project';project.mkdir()
    path=project/'.codex/config.toml';before=('plugins = {"'+PLUGIN+'" = { enabled = true }}\n').encode();atomic_write(path,before)
    with pytest.raises(SetupError):project_plan(loc,project,'codex')
    assert path.read_bytes()==before and not loc.data.exists()


@pytest.mark.parametrize('host',['codex','claude-code'])
def test_config_changed_after_plan_is_preserved(loc,host):
    global_plugin(loc,host);project=loc.home/'project';project.mkdir();plan=project_plan(loc,project,host)
    path=Path(plan['changes'][0]['path']);atomic_write(path,b'changed by another process')
    with pytest.raises(SetupError,match='changed'):apply_project_plan(loc,project,host,plan)
    assert path.read_bytes()==b'changed by another process'


@pytest.mark.parametrize('crash_after_write',[False,True])
def test_interrupted_project_migration_reuses_journal_and_original_backup(loc,monkeypatch,crash_after_write):
    import pmsetup.legacy as module
    global_plugin(loc,'codex');project=loc.home/'project';project.mkdir()
    path=project/'.codex/config.toml';atomic_write(path,b'custom = "keep"\n')
    original=module.atomic_write
    def crash(destination,content):
        if destination==path:
            if crash_after_write:original(destination,content)
            raise OSError('Fixture interruption')
        original(destination,content)
    monkeypatch.setattr(module,'atomic_write',crash)
    with pytest.raises(OSError):apply_project_plan(loc,project,'codex',project_plan(loc,project,'codex'))
    journal=journal_path(loc,project,'codex');saved=read_json(journal)
    monkeypatch.setattr(module,'atomic_write',original)
    apply_project_plan(loc,project,'codex',project_plan(loc,project,'codex'))
    after=read_json(journal)
    assert after['operation_id']==saved['operation_id'] and after['changes']==saved['changes']
    assert after['state']=='complete' and Path(after['changes'][0]['backup']).read_bytes()==b'custom = "keep"\n'


@pytest.mark.parametrize('system',['Darwin','Windows'])
@pytest.mark.parametrize('host',['codex','claude-code'])
def test_existing_local_memory_hook_is_detected_for_deferral_without_running_it(loc,system,host):
    from pmsetup.integrations import hook_command
    project=loc.home/'project';project.mkdir();interpreter=loc.home/'runtime/python';interpreter.parent.mkdir()
    interpreter.write_text('');helper=loc.home/'helpers/continuity_hook.py';helper.parent.mkdir();helper.write_text('')
    command=hook_command([interpreter,helper,'--host',host],system)
    path=project/('.codex/hooks.json' if host=='codex' else '.claude/settings.json')
    write_json(path,{'hooks':{'SessionStart':[{'hooks':[{'type':'command','command':command}]}]}})
    assert local_hook_present(project,host,'SessionStart')
    assert not local_hook_present(project,host,'PreCompact')
    assert not (project/'project_memory').exists()


@pytest.mark.parametrize('system',['Darwin','Windows'])
@pytest.mark.parametrize('host',['codex','claude-code'])
@pytest.mark.parametrize('missing',['interpreter','script'])
def test_local_memory_hook_naming_a_deleted_path_does_not_make_the_dispatcher_stand_down(loc,system,host,missing):
    # Found in a live test: a project hook still named a deleted development
    # runtime, so it could never run, yet the global dispatcher deferred to it.
    from pmsetup.integrations import hook_command
    from pmsetup.legacy import broken_memory_hooks,missing_paths
    project=loc.home/'project';project.mkdir()
    interpreter=loc.home/'deleted dev/python3.13';helper=project/'project_memory/scripts/continuity_hook.py'
    for item in ((helper,) if missing=='interpreter' else (interpreter,)):
        item.parent.mkdir(parents=True,exist_ok=True);item.write_text('')
    command=hook_command([interpreter,helper,'--host',host],system)
    path=project/('.codex/hooks.json' if host=='codex' else '.claude/settings.json')
    doc={'hooks':{'SessionStart':[{'hooks':[{'type':'command','command':command}]}]}};write_json(path,doc)
    gone=str(interpreter if missing=='interpreter' else helper)
    assert missing_paths(command)==[gone]
    assert not local_hook_present(project,host,'SessionStart')
    assert broken_memory_hooks(doc)==[('SessionStart',[gone])]
    assert read_json(path)==doc


def test_relative_or_unparsable_memory_hook_commands_are_still_respected(loc):
    project=loc.home/'project';project.mkdir()
    for command in ('python project_memory/scripts/continuity_hook.py','"unterminated project_memory/scripts/continuity_hook.py'):
        write_json(project/'.codex/hooks.json',{'hooks':{'Stop':[{'hooks':[{'type':'command','command':command}]}]}})
        assert local_hook_present(project,'codex','Stop')


def test_lookalike_plugin_name_is_not_treated_as_project_memory(loc):
    write_json(loc.home/'.claude/settings.json',{'enabledPlugins':{'my-project-memory-tools@vendor':True}})
    assert inspect_legacy(loc,['claude-code'])==[]


def test_diagnostics_does_not_report_failed_preflight_as_installed(loc):
    write_json(loc.state_file,{'format':2,'product_version':'6.3.1','integrations':{},'files':{},'hooks':{},
                              'operation':{'state':'needs_attention'},'last_error':{'code':'EXISTING_PLUGIN','message':'Old error','remedy':'Old remedy'}})
    before=loc.state_file.read_bytes();report=json.loads(Engine(loc).diagnostics(test_search=False))
    row=next(c for c in report['checks'] if c['component']=='Installation')
    assert row['status']=='needs_attention' and 'No integrations' in row['detail']
    assert loc.state_file.read_bytes()==before


def test_fresh_diagnostics_reports_not_started_and_has_no_saved_error(loc):
    report=json.loads(Engine(loc).diagnostics(test_search=False))
    assert next(c for c in report['checks'] if c['component']=='Installation')['status']=='not_started'
    assert report['last_error'] is None and not loc.state_file.exists()


@pytest.mark.parametrize('case',['new_route','local_hook','legacy_plugin','legacy_global_hook','broken_local_hook'])
def test_real_dispatcher_process_uses_one_route_and_defers_to_existing_integration(loc,case):
    import os,shutil,subprocess,sys
    from pmsetup.integrations import install_integration
    from pmsetup.ownership import Ownership
    from pmsetup.system import digest
    app=loc.release/'app';app.mkdir(parents=True)
    shutil.copy2(loc.bundle/'hook.py',app/'hook.py');shutil.copytree(loc.bundle/'pmsetup',app/'pmsetup',ignore=shutil.ignore_patterns('__pycache__'))
    project=loc.home/'fixture project';scripts=project/'project_memory/scripts';scripts.mkdir(parents=True)
    helper=scripts/'continuity_hook.py';helper.write_text("from pathlib import Path\nPath('observed-count').write_text('one')\nprint('single dispatcher effect')\n")
    state={};owner=Ownership(loc.data,state)
    state['integrations']['codex']=install_integration(loc,'codex',owner)
    state['projects']={str(project):{'hosts':['codex'],'engine_scripts':{helper.name:digest(helper)}}}
    write_json(loc.state_file,state)
    entry={'hooks':[{'type':'command','command':'python project_memory/scripts/continuity_hook.py'}]}
    if case=='local_hook':write_json(project/'.codex/hooks.json',{'hooks':{'SessionStart':[entry]}})
    if case=='broken_local_hook':
        import shlex
        gone={'hooks':[{'type':'command','command':shlex.join([str(loc.home/'deleted-dev/python3.13'),str(helper),'--host','codex'])}]}
        write_json(project/'.codex/hooks.json',{'hooks':{'SessionStart':[gone]}})
    if case=='legacy_plugin':global_plugin(loc,'codex')
    if case=='legacy_global_hook':
        path=loc.home/'.codex/hooks.json';doc=read_json(path);doc['hooks']['SessionStart'].append(entry);write_json(path,doc)
    environment=dict(os.environ,HOME=str(loc.home),USERPROFILE=str(loc.home),MEMORY_DIRECT_IO='1',PYTHONDONTWRITEBYTECODE='1')
    result=subprocess.run([sys.executable,str(app/'hook.py'),'--host','codex'],input=json.dumps({'cwd':str(project),'hook_event_name':'SessionStart'}),
                          capture_output=True,text=True,env=environment,timeout=30)
    assert result.returncode==0,result.stderr
    ran=case in {'new_route','broken_local_hook'}
    assert (project/'observed-count').exists() is ran
    assert ('single dispatcher effect' in result.stdout) is ran


@pytest.mark.parametrize('case',['recorded','upgraded_to_release','changed','extra_module'])
def test_dispatcher_runs_only_recorded_or_exact_release_helpers_and_explains_refusal(loc,case):
    # Found in a live test: after a verified engine upgrade the recorded digests
    # no longer matched, so every hook was silently refused.
    import os,shutil,subprocess,sys
    from pmsetup.integrations import install_integration
    from pmsetup.ownership import Ownership
    from pmsetup.system import digest
    app=loc.release/'app';app.mkdir(parents=True)
    shutil.copy2(loc.bundle/'hook.py',app/'hook.py');shutil.copytree(loc.bundle/'pmsetup',app/'pmsetup',ignore=shutil.ignore_patterns('__pycache__'))
    shipped=loc.release/'package/MAC_Project_Memory_6.5.1/codex-skills-folder/project-memory/scripts';shipped.mkdir(parents=True)
    body="from pathlib import Path\nPath('observed-count').write_text('one')\nprint('single dispatcher effect')\n"
    (shipped/'continuity_hook.py').write_text(body);(shipped/'memory_v62.py').write_text("VERSION = '6.5.1'\n")
    project=loc.home/'fixture project';scripts=project/'project_memory/scripts';scripts.mkdir(parents=True)
    (project/'project_memory/runtime').mkdir()
    helper=scripts/'continuity_hook.py';helper.write_text(body);(scripts/'memory_v62.py').write_text("VERSION = '6.5.0'\n")
    state={};owner=Ownership(loc.data,state)
    state['integrations']['codex']=install_integration(loc,'codex',owner)
    state['projects']={str(project):{'hosts':['codex'],'engine_scripts':{p.name:digest(p) for p in scripts.glob('*.py')}}}
    write_json(loc.state_file,state)
    if case in {'upgraded_to_release','extra_module'}:(scripts/'memory_v62.py').write_text("VERSION = '6.5.1'\n")
    if case=='changed':(scripts/'memory_v62.py').write_text("VERSION = 'edited'\n")
    if case=='extra_module':(scripts/'json.py').write_text('raise SystemExit(9)\n')
    environment=dict(os.environ,HOME=str(loc.home),USERPROFILE=str(loc.home),MEMORY_DIRECT_IO='1',PYTHONDONTWRITEBYTECODE='1')
    def call():
        return subprocess.run([sys.executable,str(app/'hook.py'),'--host','codex'],input=json.dumps({'cwd':str(project),'hook_event_name':'Stop'}),
                              capture_output=True,text=True,env=environment,timeout=30)
    result=call();assert result.returncode==0,result.stderr
    ran=case in {'recorded','upgraded_to_release'}
    assert (project/'observed-count').exists() is ran
    key=__import__('hashlib').sha256(str(project.resolve()).encode()).hexdigest()
    local=project/'project_memory/runtime/hook-dispatcher.json'
    if ran:
        assert read_json(loc.data/'hook-observations/codex'/(key+'.json'))['outcome']=='ran'
        assert not local.exists() and not (loc.data/'hook-deferrals/codex'/(key+'.json')).exists()
        assert not list(scripts.glob('__pycache__')), 'Helpers compile only into the private cache'
    else:
        refused=read_json(local)
        assert refused['outcome']=='refused' and refused['reason']=='helpers_changed' and 'Check setup' in refused['remedy']
        assert read_json(loc.data/'hook-deferrals/codex'/(key+'.json'))==refused
        assert not (loc.data/'hook-observations/codex'/(key+'.json')).exists()
        assert 'prompt' not in json.dumps(refused)
        # Setup re-verifies (records the current helpers): the next event runs and clears the note.
        if case=='changed':
            state['projects'][str(project)]['engine_scripts']={p.name:digest(p) for p in scripts.glob('*.py')}
            write_json(loc.state_file,state)
            assert call().returncode==0 and (project/'observed-count').exists() and not local.exists()


@pytest.mark.parametrize('system',['Darwin','Windows'])
def test_global_dispatcher_does_not_duplicate_unowned_legacy_global_hooks(loc,system):
    from pmsetup.integrations import install_integration,hook_command
    from pmsetup.ownership import Ownership
    from pmsetup.legacy import existing_global_hook_present
    loc.system=system;state={};owner=Ownership(loc.data,state)
    state['integrations']['codex']=install_integration(loc,'codex',owner)
    assert not existing_global_hook_present(loc,'codex','SessionStart',state)
    path=loc.home/'.codex/hooks.json';doc=read_json(path)
    old={'hooks':[{'type':'command','command':hook_command([loc.home/'old/project-memory/session_start.py'],system)}]}
    doc['hooks']['SessionStart'].append(old);write_json(path,doc)
    # A legacy hook whose script was deleted can never run; it must not block.
    assert not existing_global_hook_present(loc,'codex','SessionStart',state)
    (loc.home/'old/project-memory').mkdir(parents=True);(loc.home/'old/project-memory/session_start.py').write_text('')
    assert existing_global_hook_present(loc,'codex','SessionStart',state)
    assert not existing_global_hook_present(loc,'codex','PreCompact',state)
    assert read_json(path)==doc


@pytest.mark.parametrize('host',['codex','claude-code'])
@pytest.mark.parametrize('schema',[None,6,7,8])
def test_activation_front_door_handles_fresh_and_older_stores_without_prior_installer(loc,package,private_python,host,schema):
    import os,subprocess
    import sqlite3
    import uuid
    from activate import activate,activate_selected_project,load,core_for
    project=loc.home/'selected project';project.mkdir()
    global_path=global_plugin(loc,host);global_before=global_path.read_bytes()
    memory=project/'project_memory'
    if schema:
        memory.mkdir();(memory/'config.yaml').write_text('project_name: Legacy\nembeddings:\n  mode: off\n',encoding='utf-8')
        legacy=load('schema6_fixture',package/'codex-skills-folder/project-memory/scripts/memory_db.py')
        with sqlite3.connect(memory/'memory.sqlite') as c:
            c.executescript(legacy.DEFAULT_SCHEMA);c.execute("INSERT INTO meta VALUES('schema_version','6')")
            c.execute("INSERT INTO decisions(decision_id,status,summary,rationale,tags) VALUES('MIGRATION-TEST','implemented','Preserve synthetic history','Fixture','test')")
            c.execute("INSERT INTO embeddings VALUES('decisions','MIGRATION-TEST','fixture-model',1,?,'fixture')",(b'\x00\x00\x80\x3f',))
        if schema==7:
            result=core_for(package,memory).execute('migrate_project',{'api_version':1,'request_id':str(uuid.uuid4()),'operation_id':str(uuid.uuid4()),
                'host_session_key':'test:legacy-fixture','agent_id':'fixture','confirmed':True,'quiesced':True})
            assert result['ok']
        if schema==8:
            activate(package,project,private_python,host,apply=True,quiesced=True)
    assert not loc.state_file.exists(), 'This is an older/manual layout, not a prior installer state'
    planned=activate_selected_project(loc,package,project,private_python,host)
    assert not loc.state_file.exists() and not planned['legacy_migration']['global_settings_changed']
    if schema:
        with pytest.raises(SetupError,match='callers'):activate_selected_project(loc,package,project,private_python,host,apply=True)
    result=activate_selected_project(loc,package,project,private_python,host,apply=True,quiesced=bool(schema))
    assert result['state'] in {'installed','already_current'} and global_path.read_bytes()==global_before
    assert active_project_plugins(loc,project,host)==[]
    assert str(project) in read_json(loc.state_file)['projects']
    if schema:
        with sqlite3.connect(memory/'memory.sqlite') as c:
            assert c.execute("SELECT summary FROM decisions WHERE decision_id='MIGRATION-TEST'").fetchone()[0]=='Preserve synthetic history'
            assert c.execute("SELECT vec FROM embeddings WHERE ref_id='MIGRATION-TEST'").fetchone()[0]==b'\x00\x00\x80\x3f'
    again=activate_selected_project(loc,package,project,private_python,host,apply=True)
    assert again['state']=='already_current' and again['legacy_migration']['state']=='unchanged'


@pytest.mark.parametrize('system',['Darwin','Windows'])
@pytest.mark.parametrize('host',['codex','claude-code'])
def test_activation_removes_only_project_memory_hooks_that_can_never_run(loc,system,host):
    # Live test 14 Oct 2026: project hooks still named a deleted development runtime.
    from pmsetup.integrations import hook_command
    from pmsetup.legacy import prune_broken_memory_hooks
    project=loc.home/'project';project.mkdir()
    helper=project/'project_memory/scripts/continuity_hook.py';helper.parent.mkdir(parents=True);helper.write_text('')
    live=loc.home/'runtime/python3';live.parent.mkdir();live.write_text('')
    broken={'type':'command','command':hook_command([loc.home/'deleted-dev/python3.13',helper,'--host',host],system),'timeout':20}
    working={'type':'command','command':hook_command([live,helper,'--host',host],system),'timeout':20}
    other={'type':'command','command':'echo unrelated'}
    path=project/('.codex/hooks.json' if host=='codex' else '.claude/settings.json')
    doc={'model':'keep','hooks':{'SessionStart':[{'hooks':[broken]}],'Stop':[{'hooks':[broken,other]}],
         'PostToolUse':[{'matcher':'Bash','hooks':[working]}],'Notification':[]}}
    write_json(path,doc);original=path.read_bytes()
    removed=prune_broken_memory_hooks(loc,project,host)
    assert [r['handlers_removed'] for r in removed]==[2]
    after=read_json(path)
    assert after=={'model':'keep','hooks':{'Stop':[{'hooks':[other]}],'PostToolUse':[{'matcher':'Bash','hooks':[working]}],'Notification':[]}}
    assert Path(removed[0]['backup']).read_bytes()==original
    assert prune_broken_memory_hooks(loc,project,host)==[] and read_json(path)==after
    assert local_hook_present(project,host,'PostToolUse') and not local_hook_present(project,host,'SessionStart')
