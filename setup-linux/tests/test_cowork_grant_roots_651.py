# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The Cowork connector reads the standing grant from Setup's registry (6.5.1)."""
import json
from pathlib import Path
import sys
import uuid
import pytest
from pmsetup.cowork_grant import set_grant
from pmsetup.project_links import remember_project
from pmsetup.system import read_json, write_json

PLUGIN = Path(__file__).resolve().parents[1]/'cowork-server'
sys.path.insert(0, str(PLUGIN))
import project_memory_cowork_roots as roots
import project_memory_cowork_worker as worker
from test_cowork_roots_650 import activated
from fixture_paths import engine_root


def engine_scripts():
    # The repository engine when present, else the sealed application's own payload.
    return engine_root()/'codex-skills-folder/project-memory/scripts'


@pytest.fixture(autouse=True)
def bench_storage(monkeypatch):
    # Storage admission needs native macOS/Windows; the grant logic does not.
    # Its private-cache parent check also needs a native user temp folder.
    if sys.platform not in ('darwin', 'win32', 'linux'):
        monkeypatch.setattr(roots, 'native_storage', lambda path: None)
        def cache(path):
            Path(path).mkdir(exist_ok=True, mode=0o700)
            return Path(path)
        monkeypatch.setattr(roots, 'private_cache', cache)


def test_bundle_carries_only_an_active_well_formed_grant(loc):
    root, scripts, registry = activated(loc)
    assert registry.approved_bundle(root)['grant'] is None
    set_grant(loc, root, True)
    grant = read_json(loc.state_file)['projects'][str(root)]['cowork_grant']
    assert registry.approved_bundle(root)['grant'] == {'grant_id': grant['grant_id'], 'granted_ms': grant['granted_ms']}
    for bad in ({'state': 'revoked'}, {'grant_id': 'not-a-uuid'}, {'granted_ms': 'soon'}, {'granted_ms': True}):
        state = read_json(loc.state_file); state['projects'][str(root)]['cowork_grant'] = {**grant, **bad}
        write_json(loc.state_file, state)
        assert registry.approved_bundle(root)['grant'] is None


def test_turning_the_grant_off_refuses_a_call_already_in_flight(loc):
    root, scripts, registry = activated(loc); set_grant(loc, root, True)
    with registry.snapshot(root) as snapshot:
        assert snapshot.revalidate()['grant'] is not None
        set_grant(loc, root, False)
        with pytest.raises(roots.RootDenied):
            snapshot.revalidate()


def test_helpers_equal_to_the_installed_release_are_admitted_after_an_upgrade(loc):
    root, scripts, registry = activated(loc, '6.5.0')
    shipped = loc.data/'releases'/roots.RELEASE_VERSION/'package/MAC_Project_Memory/codex-skills-folder/project-memory/scripts'
    shipped.mkdir(parents=True)
    upgraded = 'raise RuntimeError("Never import")\nVERSION = '+repr(roots.RELEASE_VERSION)+'\nAPI_VERSION,DURABLE_VERSION,CONTINUITY_VERSION,CHECKPOINT_VERSION=2,8,3,3\n'
    (scripts/'memory_v62.py').write_text(upgraded)
    for path in scripts.iterdir():
        if path.suffix == '.py' or path.name in roots.POLICY_ASSETS:
            (shipped/path.name).write_bytes(path.read_bytes())
    assert registry.approved_bundle(root)['version'] == roots.RELEASE_VERSION
    (scripts/'memory_db.py').write_text('edited after the upgrade')
    with pytest.raises(roots.RootDenied) as refused:
        registry.approved_bundle(root)
    assert refused.value.code == 'ENGINE_CHANGED'


@pytest.mark.parametrize('engine_has_grant_support', [True, False])
def test_worker_registers_the_grant_observer_only_while_granted_and_supported(loc, monkeypatch, engine_has_grant_support):
    root, scripts, registry = activated(loc, '6.5.1')
    (scripts/'memory_db.py').write_text(
        'def execute_v61(db, operation, request, **options):\n'
        '    caps = options.get("adapter_capabilities") or {}\n'
        '    observer = caps.get("current_request_observer") or {}\n'
        '    return {"api_version": 2, "ok": True, "status": "fixture",\n'
        '            "data": {"grant": caps.get("standing_grant"), "coverage": observer.get("coverage")}}\n')
    if engine_has_grant_support:
        (scripts/'memory_v651_standing_grant.py').write_bytes((engine_scripts()/'memory_v651_standing_grant.py').read_bytes())
    state = read_json(loc.state_file); remember_project(state, root, 'cowork'); write_json(loc.state_file, state)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setattr(worker.os, 'environ', dict(worker.os.environ))
    # In-process call: on Windows only the isolated worker entry point may run
    # (it contains its child processes first; test_cowork_windows_job_650 covers
    # that refusal). The grant observer logic is the same on every system.
    monkeypatch.setattr(worker, 'WINDOWS_WORKER', False)
    def call():
        with registry.snapshot(root) as snapshot:
            envelope = {'format': 1, 'registry': str(loc.state_file), 'project_root': str(root),
                        'snapshot': str(snapshot.scripts), 'version': snapshot.version,
                        'registry_sha256': snapshot.registry_sha256, 'files_sha256': snapshot.files_sha256,
                        'operation': 'discover', 'request': {'api_version': 2, 'request_id': str(uuid.uuid4())}}
            return json.loads(worker.execute(envelope))
    assert call()['data'] == {'grant': None, 'coverage': None}
    set_grant(loc, root, True)
    grant = read_json(loc.state_file)['projects'][str(root)]['cowork_grant']
    data = call()['data']
    if engine_has_grant_support:
        assert data == {'grant': {'grant_id': grant['grant_id'], 'granted_ms': grant['granted_ms']}, 'coverage': 'cowork_standing_grant'}
    else:
        assert data == {'grant': None, 'coverage': None}
