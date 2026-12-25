# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

from pmsetup.project_setup import ProjectSetup, process_blockers, wait_for_idle
from pmsetup.projects import inspect_project
from pmsetup.system import SetupError, Cancelled, read_json, write_json, setup_lock


def projects(loc):
    result=[]
    for name in ('one','two'):
        root=loc.home/name;root.mkdir();result.append(inspect_project(root))
    return result


@pytest.mark.parametrize('platform',['Darwin','Windows'])
def test_busy_detection_is_read_only_and_scoped_to_hosts_and_memory_paths(loc,platform):
    loc.system=platform;rows=projects(loc)
    inventory=[{'pid':2,'username':'u','name':'Codex.exe','cmdline':['Codex.exe']},
        {'pid':3,'username':'u','name':'python','cmdline':['python',str(Path(rows[0].path)/'project_memory/mcp-server/server.py')]},
        {'pid':4,'username':'u','name':'python','cmdline':['python','/unrelated/tool.py']},
        {'pid':5,'username':'someone-else','name':'Codex.exe','cmdline':['Codex.exe']}]
    found=process_blockers(rows,['codex'],processes=inventory,current_pid=99,username='u')
    assert {r['pid'] for r in found}=={2,3}
    assert not process_blockers(rows,['cowork'],processes=[inventory[0]],current_pid=99,username='u')


def test_uninspectable_owned_python_process_refuses_quiescence(loc):
    with pytest.raises(SetupError):process_blockers(projects(loc),['codex'],current_pid=1,username='u',
        processes=[{'pid':2,'name':'python','username':'u','cmdline':None}])


def test_exited_zombie_process_never_blocks_an_update_710(loc):
    # 7.1: a zombie's command line can't be read; it has exited, so it is skipped, not refused
    rows=projects(loc)
    zombie={'pid':2,'name':'python3','username':'u','cmdline':None,'status':'zombie'}
    assert process_blockers(rows,['codex'],current_pid=1,username='u',processes=[zombie])==[]
    assert process_blockers(rows,['codex'],current_pid=1,username='u',processes=[dict(zombie,name='Codex',pid=3)])==[]
    # a live helper that can't be read still refuses, as before
    with pytest.raises(SetupError):process_blockers(rows,['codex'],current_pid=1,username='u',
        processes=[zombie,{'pid':4,'name':'python3','username':'u','cmdline':None,'status':'sleeping'}])


def test_pause_while_waiting_never_stops_or_upgrades_any_process(loc):
    cancel=threading.Event();cancel.set()
    with pytest.raises(Cancelled):wait_for_idle(projects(loc),['codex'],lambda *a:None,cancel,
        probe=lambda *a:pytest.fail('Already paused setup should not probe'))


def test_busy_timeout_does_not_turn_into_permission_to_upgrade(loc):
    with pytest.raises(SetupError) as error:wait_for_idle(projects(loc),['codex'],lambda *a:None,threading.Event(),
        probe=lambda *a:[{'name':'Codex','pid':2}],timeout=0)
    assert error.value.code=='PROJECTS_IN_USE' and not loc.state_file.exists()


def test_changed_root_is_refused_before_preflight_or_install(loc):
    rows=projects(loc);(Path(rows[0].path)/'project_memory').mkdir()
    service=ProjectSetup(loc,idle_probe=lambda *a:pytest.fail('Changed selection must fail first'))
    with pytest.raises(SetupError):service.prepare(rows,['codex'])


def test_batch_plans_every_host_before_applying_and_isolates_project_failure(loc):
    rows=projects(loc);calls=[];done=set();write_json(loc.state_file,{'format':2,'projects':{}})
    def runner(args,**kw):
        root=str(args[args.index('--project')+1]);host=args[args.index('--host')+1];apply='--apply' in args
        calls.append((root,host,apply))
        # Prove parent batch lock does not deadlock the activator's distinct state lock.
        with setup_lock(loc.data):pass
        if root==rows[0].path and host=='claude-code':return SimpleNamespace(returncode=1,stdout=json.dumps({'ok':False,'code':'FIXTURE_CONFLICT','message':'existing connection conflict'}))
        if apply:done.add((root,host));assert '--quiesced' in args
        state='installed' if apply else 'already_current' if (root,host) in done else 'plan'
        return SimpleNamespace(returncode=0,stdout=json.dumps({'ok':True,'state':state}))
    result=ProjectSetup(loc,idle_probe=lambda *a:[],runner=runner).apply(rows,['codex','claude-code'])
    assert result[0]['state']=='needs_attention' and not any(apply for root,host,apply in calls if root==rows[0].path)
    assert result[1]['state']=='installed' and all(x['installation_verified'] for x in result[1]['hosts'].values())
    assert read_json(loc.state_file)['project_results']==result


def test_reopened_host_stops_apply_after_planning(loc):
    rows=projects(loc)[:1];calls=[];observations=iter([[],[{'name':'Codex','pid':9}]])
    def runner(args,**kw):calls.append(args);return SimpleNamespace(returncode=0,stdout='{"ok":true,"state":"plan"}')
    result=ProjectSetup(loc,idle_probe=lambda *a:next(observations),runner=runner).apply(rows,['codex'])
    assert result[0]['state']=='needs_attention' and result[0]['code']=='PROJECTS_IN_USE'
    assert all('--apply' not in args for args in calls)


def test_current_project_runs_no_mutating_activator(loc):
    rows=projects(loc)[:1];calls=[]
    def runner(args,**kw):calls.append(args);return SimpleNamespace(returncode=0,stdout='{"ok":true,"state":"already_current"}')
    result=ProjectSetup(loc,idle_probe=lambda *a:pytest.fail('No mutation needs no idle wait'),runner=runner).apply(rows,['codex'])
    assert result[0]['state']=='installed' and all('--apply' not in args for args in calls)


def test_failed_postcheck_is_not_reported_as_installed(loc):
    rows=projects(loc)[:1]
    def runner(args,**kw):return SimpleNamespace(returncode=0,stdout=json.dumps({'ok':True,'state':'installed' if '--apply' in args else 'plan'}))
    result=ProjectSetup(loc,idle_probe=lambda *a:[],runner=runner).apply(rows,['codex'])
    assert result[0]['state']=='needs_attention' and result[0]['code']=='PROJECT_VERIFY'


def test_real_activator_batch_installs_and_rechecks_only_the_chosen_disposable_project(loc,package,private_python):
    import shutil
    from pmsetup import VERSION,ENGINE_VERSION
    from pmsetup.system import run
    rows=projects(loc);target=rows[0]
    shutil.copytree(loc.bundle/'pmsetup',loc.release/'app/pmsetup',ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy2(loc.bundle/'activate.py',loc.release/'app/activate.py')
    shutil.copytree(package,loc.release/'package'/package.name)
    write_json(loc.state_file,{'format':2,'product_version':VERSION,'projects':{}})
    def fixture_runtime(args,**kwargs):
        # Use the already prepared private Python; all settings/projects remain in the fixture.
        return run([private_python,*args[1:]],**kwargs)
    service=ProjectSetup(loc,idle_probe=lambda *a:[],runner=fixture_runtime)
    result=service.apply([target],['codex'])
    assert result[0]['state']=='installed',result
    memory=Path(target.path)/'project_memory'
    assert read_json(memory/'RELEASE-SCOPE.json')['release_version']==ENGINE_VERSION
    assert not (Path(rows[1].path)/'project_memory').exists()
    assert target.path in read_json(loc.state_file)['projects']
    assert not (loc.home/'.codex/config.toml').exists(), 'No global Codex setting is edited by project activation'
