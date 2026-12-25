#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Verify delivered bytes and nested archives. No native qualification claim."""
from pathlib import Path
import hashlib,io,json,sys,zipfile
ROOT=Path(__file__).resolve().parent
IGNORE={'SOURCE-MANIFEST.json','SHA256SUMS.txt','.DS_Store'}
def files(root):
    return sorted(p for p in root.rglob('*') if p.is_file() and not p.is_symlink() and
                  '__pycache__' not in p.parts and p.name not in IGNORE and p.suffix not in {'.pyc','.orig','.rej'})
def check_archive(path):
    with zipfile.ZipFile(path) as archive:
        names=archive.namelist()
        assert len(names)==len(set(names)), 'duplicate archive path'
        assert not archive.testzip(),'corrupt archive member'
        for name in names:
            assert not name.startswith(('/', '\\')) and '..' not in Path(name).parts,'unsafe archive path'
            assert not name.endswith(('.sqlite','.sqlite-wal','.sqlite-shm')), 'live state in package'
def main():
    assert not any(p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()) for p in ROOT.rglob('*')), 'symbolic package path refused'
    manifest=json.loads((ROOT/'SOURCE-MANIFEST.json').read_text())
    actual={p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files(ROOT)}
    assert actual==manifest['files'],'package inventory/hash mismatch'
    for p in ROOT.iterdir():
        if p.suffix in {'.zip','.plugin','.skill'}:check_archive(p)
    canonical=ROOT/'codex-skills-folder/project-memory/scripts'
    for plugin in ('codex-plugin-folder','claude-plugin-folder'):
        for name in manifest['changed_runtime_files']:
            for target in (ROOT/plugin/'project-memory/skills/project-memory/scripts',ROOT/plugin/'project-memory/mcp-server'):
                assert (target/name).read_bytes()==(canonical/name).read_bytes(),str(target/name)+' differs'
    scope=json.loads((ROOT/'RELEASE-SCOPE.json').read_text());assert scope['certified'] is False and scope['native_host_qualified'] is False and not scope['handoff_enabled']
    print(json.dumps({'integrity':'verified','files':len(actual),'version':manifest['version'],'native_host_qualified':False,'production_host_confirmation_provider_installed':False}))
if __name__=='__main__':main()
