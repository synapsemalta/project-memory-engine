# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Exact Cowork routing admission with no engine execution or SQLite access."""
import hashlib
import json
import os
from pathlib import Path
import sys
import pytest
from pmsetup.project_links import remember_project
from pmsetup.system import write_json,read_json

PLUGIN=Path(__file__).resolve().parents[1]/'cowork-server'
sys.path.insert(0,str(PLUGIN))
import project_memory_cowork_roots as roots


def activated(loc,version='6.4.2'):
    root=loc.home/'project';scripts=root/'project_memory/scripts';scripts.mkdir(parents=True)
    for name in roots.REQUIRED:
        (scripts/name).write_text('raise RuntimeError("This fixture must never be imported")\n')
    (scripts/'memory_v62.py').write_text('raise RuntimeError("Never import")\nVERSION = '+repr(version)+'\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION,CHECKPOINT_VERSION=2,8,3,3\n')
    (scripts/'handoff_qualification.json').write_text('{"qualified_profiles":[]}')
    (scripts/'handoff_numerical_policy.json').write_text('{"fixture":"policy asset"}')
    (scripts/'unrelated.json').write_text('{"unrelated":"not an approved helper asset"}')
    for name in ('memory.sqlite','continuity.sqlite'):(root/'project_memory'/name).write_bytes(b'Never open this fixture database')
    state={};remember_project(state,root,'cowork');write_json(loc.state_file,state)
    return root,scripts,roots.RootRegistry(loc.state_file)


@pytest.mark.parametrize('version',['6.4.2','6.5.0'])
def test_approved_snapshot_contains_only_hash_verified_helpers_and_policy(loc,version):
    root,scripts,registry=activated(loc,version)
    before={p.name:p.read_bytes() for p in (root/'project_memory').glob('*.sqlite')}
    assert registry.roots()==[str(root)]
    with registry.snapshot(root) as snapshot:
        copied=snapshot.scripts
        assert snapshot.version==version and snapshot.root==root
        assert {p.name for p in copied.iterdir()}==roots.REQUIRED|roots.POLICY_ASSETS
        assert all((copied/name).read_bytes()==(scripts/name).read_bytes() for name in roots.REQUIRED)
        snapshot.revalidate()
    assert not copied.exists()
    assert before=={p.name:p.read_bytes() for p in (root/'project_memory').glob('*.sqlite')}


@pytest.mark.parametrize('kind',['missing','descendant','sibling','relative','parent-traversal','none','wrong-host'])
def test_exact_activation_is_required_before_any_helper_read(loc,monkeypatch,kind):
    root,scripts,registry=activated(loc)
    selected=root
    if kind=='missing':selected=loc.home/'other'
    elif kind=='descendant':selected=root/'nested'
    elif kind=='sibling':selected=loc.home/'project-suffix'
    elif kind=='relative':selected='project'
    elif kind=='parent-traversal':selected=str(root/'child')+'/..'
    elif kind=='none':selected=None
    elif kind=='wrong-host':
        state=read_json(loc.state_file);state['projects'][str(root)]['hosts']=['codex'];write_json(loc.state_file,state)
    observed=[];original=roots.read_file
    def read(path,*args,**kwargs):observed.append(Path(path));return original(path,*args,**kwargs)
    monkeypatch.setattr(roots,'read_file',read)
    with pytest.raises(roots.RootDenied):registry.approved_bundle(selected)
    assert observed==[loc.state_file]


@pytest.mark.parametrize('change',['changed-source','missing-source','bad-name','bad-digest','unknown-asset'])
def test_changed_or_invalid_inventory_cannot_be_snapshotted(loc,change):
    root,scripts,registry=activated(loc);state=read_json(loc.state_file);entry=state['projects'][str(root)]
    if change=='changed-source':(scripts/'memory_db.py').write_text('changed')
    elif change=='missing-source':(scripts/'memory_db.py').unlink()
    elif change=='bad-name':entry['engine_scripts']['../escaped.py']='a'*64
    elif change=='bad-digest':entry['engine_scripts']['memory_db.py']='invalid'
    elif change=='unknown-asset':entry['engine_assets']['unrelated.json']=hashlib.sha256((scripts/'unrelated.json').read_bytes()).hexdigest()
    write_json(loc.state_file,state)
    with pytest.raises(roots.RootDenied):
        with registry.snapshot(root):pytest.fail('Invalid snapshot was yielded')
    assert not (loc.data/'cowork-runtime').exists()


@pytest.mark.parametrize('body',["VERSION='6.8.0'\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION=2,8,3",
    "VERSION='6.4.2'\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION=1,8,3",
    "VERSION='6.4.2'\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION=True,8,3",
    "VERSION='6.4.2'\nVERSION='6.5.0'\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION=2,8,3",
    "VERSION=read_version()\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION=2,8,3"])
def test_version_contract_is_literal_unambiguous_and_supported(body):
    with pytest.raises(roots.RootDenied):roots.engine_version(body.encode())


@pytest.mark.parametrize('version',['6.5.1','6.5.2','6.5.3','6.5.10','6.6.9','6.7.0','6.7.1','7.0.0','7.0.1','7.1.0'])
def test_later_6_5_patches_keep_the_connector_working(version):
    # 7.0: 7.x keeps API 2 and schemas 8/3, so the 7.0 connector keeps working with later 7.x engines too.
    body="VERSION='"+version+"'\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION=2,8,3"
    assert roots.engine_version(body.encode())==version


@pytest.mark.parametrize('version',['6.5','6.5.x','6.5.1a','6.50.1','16.5.1','6.5.1\n'])
def test_malformed_patch_versions_are_refused(version):
    body="VERSION="+repr(version)+"\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION=2,8,3"
    with pytest.raises(roots.RootDenied):roots.engine_version(body.encode())


@pytest.mark.parametrize('change',['revoke','source','registration'])
def test_snapshot_is_invalidated_by_fresh_revocation_or_helper_change(loc,change):
    root,scripts,registry=activated(loc)
    with registry.snapshot(root) as snapshot:
        if change=='source':(scripts/'memory_db.py').write_text('new bytes')
        else:
            state=read_json(loc.state_file)
            if change=='revoke':state['projects'].clear()
            else:state['updated']='different activation state'
            write_json(loc.state_file,state)
        with pytest.raises(roots.RootDenied):snapshot.revalidate()


@pytest.mark.parametrize('change',['copied-code','extra-module'])
def test_snapshot_bytes_are_rechecked_before_delegation(loc,change):
    root,_,registry=activated(loc)
    with registry.snapshot(root) as snapshot:
        path=snapshot.scripts/('memory_db.py' if change=='copied-code' else 'unapproved.py')
        path.write_text('changed private snapshot')
        with pytest.raises(roots.RootDenied) as error:snapshot.revalidate()
        assert error.value.code=='SNAPSHOT_CHANGED'


def test_unknown_system_refuses_before_registry_read(loc,monkeypatch):
    _,_,registry=activated(loc)
    monkeypatch.setattr(roots.sys,'platform','freebsd14')
    with pytest.raises(roots.RootDenied) as error:registry.roots()
    assert error.value.code=='NATIVE_HOST_REQUIRED'


@pytest.mark.skipif(os.name=='nt',reason='mount points of a Linux computer')
@pytest.mark.parametrize('kind,admitted',[('ext4',True),('btrfs',True),('xfs',True),('overlay',True),
    ('9p',False),('virtiofs',False),('fuse',False),('fuse.lima',False),('fuse.sshfs',False),('nfs4',False),('cifs',False),('smb3',False)])
def test_a_linux_computers_own_disk_is_admitted_and_a_shared_folder_never(loc,monkeypatch,kind,admitted):
    """8.0.5 for Linux: the disk decides. Cowork's own Linux machine sees this computer's folders through a shared
    folder (9p, virtiofs or fuse), so there every live store stays refused, and nothing is read from it."""
    import io,pm_cowork_storage as storage
    root,_,registry=activated(loc);home=os.path.realpath(loc.home)
    table=('21 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw\n'
           f'40 21 0:52 / {home} rw,relatime shared:2 - {kind} source rw\n')
    monkeypatch.setattr(roots.sys,'platform','linux')
    monkeypatch.setattr(storage,'open',lambda path,**kw:io.StringIO(table),raising=False)
    if admitted:
        assert registry.roots()==[str(root)]
        return
    with pytest.raises(storage.StorageAdmissionError) as error:registry.roots()
    assert error.value.code=='STORAGE_REMOTE_UNSUPPORTED'


def test_shared_filesystem_admission_failure_never_creates_snapshot(loc,monkeypatch):
    root,_,registry=activated(loc);original=roots.native_storage
    def reject(path):
        if path==root:raise roots.RootDenied('STORAGE_REMOTE_UNSUPPORTED','Fixture FUSE refusal')
        return original(path)
    monkeypatch.setattr(roots,'native_storage',reject)
    with pytest.raises(roots.RootDenied):
        with registry.snapshot(root):pytest.fail('Shared filesystem was admitted')
    assert not (loc.data/'cowork-runtime').exists()


@pytest.mark.skipif(os.name=='nt',reason='Native Windows ACL rules are enforced by the vendored storage guard')
def test_registry_with_other_writers_is_refused(loc):
    _,_,registry=activated(loc);loc.state_file.chmod(0o666)
    with pytest.raises(roots.RootDenied) as error:registry.roots()
    assert error.value.code=='REGISTRY_UNTRUSTED'


@pytest.mark.skipif(os.name=='nt',reason='Native Windows uses the existing private-directory ACL guard')
@pytest.mark.parametrize('change',['cache','parent'])
def test_other_writers_cannot_replace_a_snapshot_directory(loc,change):
    root,_,registry=activated(loc)
    if change=='cache':
        cache=loc.data/'cowork-runtime';cache.mkdir(mode=0o700);cache.chmod(0o777)
    else:loc.data.chmod(0o777)
    with pytest.raises(roots.RootDenied) as error:
        with registry.snapshot(root):pytest.fail('An untrusted cache was used')
    assert error.value.code=='CACHE_UNTRUSTED'


def test_symlinked_helper_is_refused_without_reading_through_it(loc):
    root,scripts,registry=activated(loc);path=scripts/'memory_db.py';body=path.read_bytes();path.unlink()
    target=loc.home/'target.py';target.write_bytes(body)
    try:path.symlink_to(target)
    except OSError:pytest.skip('Symlink creation unavailable for this account')
    with pytest.raises((roots.RootDenied,OSError)):registry.approved_bundle(root)


def test_registry_and_helper_bounds_are_enforced_before_snapshot(loc,monkeypatch):
    root,_,registry=activated(loc)
    monkeypatch.setattr(roots,'MAX_REGISTRY_BYTES',16)
    with pytest.raises(roots.RootDenied):registry.approved_bundle(root)
    monkeypatch.setattr(roots,'MAX_REGISTRY_BYTES',8*1024*1024);monkeypatch.setattr(roots,'MAX_SOURCE_BYTES',8)
    with pytest.raises(roots.RootDenied):registry.approved_bundle(root)


def test_duplicate_registry_keys_are_rejected(loc):
    loc.data.mkdir(parents=True);loc.state_file.write_text('{"projects":{},"projects":{}}');loc.state_file.chmod(0o600)
    with pytest.raises(roots.RootDenied):roots.RootRegistry(loc.state_file).read()


def test_vendored_storage_guards_match_the_current_canonical_sources():
    from fixture_paths import engine_root
    suffix='codex-skills-folder/project-memory/scripts'
    pairs=[('pm_cowork_storage.py',engine_root('mac')/suffix/'memory_v65_storage.py'),
           ('pm_cowork_windows_fs.py',engine_root('windows')/suffix/'memory_v62_fs.py')]
    for copied,source in pairs:assert (PLUGIN/copied).read_bytes()==source.read_bytes()
