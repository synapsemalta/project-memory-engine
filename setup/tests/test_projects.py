# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
import json
from pathlib import Path

import pytest

from pmsetup.projects import discover_projects, inspect_project
from pmsetup.system import write_json


def installed(path, version):
    (path/'project_memory/scripts').mkdir(parents=True)
    write_json(path/'project_memory/RELEASE-SCOPE.json', {'release_version':version})
    (path/'project_memory/scripts/memory_v62.py').write_text(f'VERSION = "{version}"\nraise RuntimeError("must not execute")\n')


@pytest.mark.parametrize('platform',['Darwin','Windows'])
def test_discovery_combines_host_metadata_deduplicates_and_never_reads_chats(loc,platform):
    loc.system=platform;project=loc.home/'a project';installed(project,'6.3.8')
    write_json(loc.home/'.codex/.codex-global-state.json', {'electron-saved-workspace-roots':[str(project)],
        'local-projects':{'opaque':{'name':'Studio','rootPaths':[str(project)]}},
        'thread-workspace-root-hints':{'do-not-import':'/irrelevant/chat'}})
    write_json(loc.home/'.claude.json',{'projects':{str(project):{}},'secret':'never include'})
    before={p:p.read_bytes() for p in loc.home.rglob('*') if p.is_file()}
    rows,warnings=discover_projects(loc,{'projects':{str(project):{'hosts':['codex']}}})
    assert len(rows)==1 and not warnings
    assert set(rows[0].hosts)=={'codex','claude-code'} and rows[0].version=='6.3.8'
    assert rows[0].action=='Update' and rows[0].recommended
    assert 'secret' not in json.dumps(rows[0].json()) and '/irrelevant' not in json.dumps(rows[0].json())
    assert {p:p.read_bytes() for p in before}==before


def test_discovery_includes_trusted_config_roots_and_manual_folder(loc):
    one=loc.home/'one';two=loc.home/'two';one.mkdir();two.mkdir()
    config=loc.home/'.codex/config.toml';config.parent.mkdir()
    config.write_text('[projects.'+json.dumps(str(one))+']\ntrust_level="trusted"\n')
    rows,warnings=discover_projects(loc,extra=[two])
    assert {r.path for r in rows}=={str(one),str(two)} and not warnings
    assert all(r.action=='Install' and not r.recommended for r in rows)


def test_malformed_host_metadata_does_not_hide_other_projects(loc):
    project=loc.home/'one';project.mkdir()
    bad=loc.home/'.codex/.codex-global-state.json';bad.parent.mkdir();bad.write_text('{invalid')
    write_json(loc.home/'.claude.json',{'projects':{str(project):{}}})
    rows,warnings=discover_projects(loc)
    assert len(rows)==1 and warnings and bad.read_text()=='{invalid'


@pytest.mark.parametrize('version,action,selectable',[('current','Check setup',True),('99.0.0','Needs attention',False),('6.3.7','Update',True)])
def test_versions_come_from_installed_files_and_refuse_downgrade(tmp_path,version,action,selectable):
    from pmsetup import ENGINE_VERSION
    if version=='current':version=ENGINE_VERSION
    root=tmp_path/'project';installed(root,version);row=inspect_project(root)
    assert row.version==version and row.action==action and row.selectable==selectable


def test_conflicting_version_evidence_is_not_guessed(tmp_path):
    root=tmp_path/'project';installed(root,'6.3.7')
    (root/'project_memory/scripts/memory_v62.py').write_text('VERSION="6.3.8"\n')
    row=inspect_project(root)
    assert not row.selectable and 'disagree' in row.detail


def test_unknown_legacy_version_is_inspected_without_inventing_a_release(tmp_path):
    root=tmp_path/'project';(root/'project_memory').mkdir(parents=True)
    (root/'project_memory/config.yaml').write_text('project_name: legacy\n')
    row=inspect_project(root)
    assert row.selectable and row.version is None and row.action=='Inspect and update'


def test_missing_folder_is_visible_but_unselectable(tmp_path):
    row=inspect_project(tmp_path/'unavailable')
    assert not row.selectable and row.action=='Needs attention'


def test_linked_folder_cannot_silently_retarget_an_upgrade(tmp_path):
    root=tmp_path/'real';root.mkdir();link=tmp_path/'alias'
    import os,subprocess
    if os.name=='nt':subprocess.run(['cmd','/c','mklink','/J',str(link),str(root)],check=True,capture_output=True)
    else:link.symlink_to(root,target_is_directory=True)
    row=inspect_project(link)
    assert not row.selectable


def test_change_after_selection_changes_identity(tmp_path):
    root=tmp_path/'project';installed(root,'6.3.7');first=inspect_project(root)
    write_json(root/'project_memory/RELEASE-SCOPE.json',{'release_version':'6.3.8'})
    (root/'project_memory/scripts/memory_v62.py').write_text('VERSION="6.3.8"\n')
    assert inspect_project(root).identity!=first.identity
