# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Installer integration accepts only verified adapter overlays and exports them."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import uuid
import zipfile
import pytest
from pmsetup import APPLICATION_FILES
from pmsetup.adapter_inventory import verify_application,expected_bundle,InstalledCodeChanged
from pmsetup.cowork_plugin import package
from pmsetup.system import write_json
from fixture_paths import engine_root


@pytest.fixture
def repair(loc,monkeypatch):
    scripts=engine_root()/'codex-skills-folder/project-memory/scripts'
    monkeypatch.syspath_prepend(str(scripts))
    # The source tree retains historical version literals. This is a private
    # installed-6.5 fixture, not a change to the running application or home.
    source=loc.home/'repair-bundle';source.mkdir()
    shutil.copytree(loc.bundle/'pmsetup',source/'pmsetup',ignore=shutil.ignore_patterns('__pycache__'))
    for name in APPLICATION_FILES:
        target=source/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(loc.bundle/name,target)
    init=source/'pmsetup/__init__.py';init.write_text(init.read_text().replace('"6.4.2"','"6.5.0"'))
    monkeypatch.setattr(loc,'bundle',source)
    root=loc.release/'app';shutil.copytree(source,root)
    baseline=expected_bundle(loc);write_json(loc.release/'installed-bundle.json',{'application_files':baseline})
    import memory_v65_adapter_bundle as bundle
    import memory_v65_adapter_update as updater
    directory=loc.home/'adapter-release';directory.mkdir();name='cowork-server/memory_v65_adapter_cowork.py'
    raw=(root/name).read_bytes()+b'\n# fixture code-only adapter revision\n'
    p=directory/'payload'/name;p.parent.mkdir(parents=True);p.write_bytes(raw)
    # The installer accepts adapters for its exact core release only, so name the
    # bundled engine's own version (it changes with every release).
    core=re.search(r"^VERSION = '([0-9]+[.][0-9]+[.][0-9]+)'$",(scripts/'memory_v62.py').read_text(encoding='utf-8'),re.M).group(1)
    metadata={'format':bundle.FORMAT,'release_version':core+'-fixture.3','engine_version':core,
        'target':'application','hosts':['cowork'],'adapter_versions':{'cowork':bundle.version(raw)},
        'files':{name:bundle.digest(raw)}}
    blob=json.dumps(metadata).encode();(directory/'ADAPTER-RELEASE.json').write_bytes(blob)
    return loc,root,baseline,directory,bundle.digest(blob),updater


def test_installer_accepts_exact_repair_but_core_changes_still_refuse(repair,monkeypatch):
    loc,root,baseline,directory,sha,updater=repair
    prior=(loc.release/'installed-bundle.json').read_bytes()
    monkeypatch.setattr(sqlite3,'connect',lambda *a,**k:pytest.fail('Adapter repair opened SQLite'))
    receipt=updater.update(root,directory,sha,str(uuid.uuid4()),quiesced=True)
    current=verify_application(loc)
    assert current!=baseline and set(current)==set(baseline)
    assert receipt['cowork_plugin_reimport_required'] and not receipt['host_permissions_approved']
    assert (loc.release/'installed-bundle.json').read_bytes()==prior
    (root/'hook.py').write_bytes(b'outside the adapter boundary')
    with pytest.raises(InstalledCodeChanged):verify_application(loc)


def test_repaired_plugin_export_binds_current_code_and_new_generation_without_importing(repair):
    loc,root,baseline,directory,sha,updater=repair
    old=package(loc);op=str(uuid.uuid4());updater.update(root,directory,sha,op,quiesced=True)
    exported=package(loc);assert exported!=old and exported==package(loc)
    assert not (loc.data/'plugins').exists()
    with zipfile.ZipFile(io.BytesIO(exported)) as z:
        marker=json.loads(z.read('mcp-host/ADAPTER-ACTIVATION.json'))
        assert marker['kind']=='plugin' and marker['hosts']['cowork']['generation']==op
        assert json.loads(z.read('.claude-plugin/plugin.json'))['version'].endswith(op.replace('-',''))
        for name,sha in marker['hosts']['cowork']['files'].items():
            assert hashlib.sha256(z.read('mcp-host/'+name)).hexdigest()==sha
        manifest=json.loads(z.read('mcp-host/ADAPTER-MANIFEST.json'))
        checksum=manifest.pop('sha256')
        assert checksum==hashlib.sha256(json.dumps(manifest,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        assert manifest['current_native_qualification'] is False and manifest['capability_grants']==[]
        for name,sha in manifest['source_bindings'].items():
            assert hashlib.sha256(z.read('mcp-host/'+name)).hexdigest()==sha
    next_op=str(uuid.uuid4());updater.rollback(root,'application',op,next_op,quiesced=True)
    reverted=package(loc);assert reverted!=old and reverted!=exported
    assert verify_application(loc)==baseline
    with zipfile.ZipFile(io.BytesIO(reverted)) as z:
        assert json.loads(z.read('mcp-host/ADAPTER-ACTIVATION.json'))['hosts']['cowork']['generation']==next_op


def test_interrupted_repair_cannot_export_or_reuse_installer_qualification(repair):
    loc,root,baseline,directory,sha,updater=repair
    def interrupt(stage):
        if stage=='marked_updating':raise RuntimeError('process lost')
    with pytest.raises(RuntimeError):updater.update(root,directory,sha,str(uuid.uuid4()),quiesced=True,step=interrupt)
    with pytest.raises(ValueError):verify_application(loc)
    with pytest.raises(Exception) as error:package(loc)
    assert getattr(error.value,'code',None)=='ADAPTER_REPAIR_INCOMPLETE'


@pytest.mark.parametrize('case',['duplicate','oversized','nonregular','invalid_hash'])
def test_installer_inventory_retains_strict_bounded_nonblocking_reads(repair,case):
    loc,root,baseline,directory,sha,updater=repair
    marker=loc.release/'installed-bundle.json'
    if case=='duplicate':
        data=json.dumps(baseline);marker.write_text('{"application_files":'+data+',"application_files":'+data+'}')
    elif case=='oversized':marker.write_bytes(b' '*(8*1024*1024+1))
    elif case=='nonregular':
        marker.unlink()
        if hasattr(os,'mkfifo'):os.mkfifo(marker)
        else:marker.mkdir()
    else:
        baseline['hook.py']=None;write_json(marker,{'application_files':baseline})
    with pytest.raises((OSError,ValueError)):verify_application(loc)
