#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Quiesced 6.5 additive schema-8/3 upgrade and verified code-only rollback.

No terminal confirmation loop. --apply --quiesced is the one explicit installer
action. Backups are a pair; never restore either database or old scripts alone.
"""
import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

VERSION = '8.3.1'
BEGIN = '# BEGIN PROJECT MEMORY ' + VERSION
END = '# END PROJECT MEMORY ' + VERSION


def helpers():
    scripts = plain(Path(__file__).resolve().parent / 'codex-skills-folder/project-memory/scripts')
    # Only these imports participate in upgrade/rollback. An unrelated MCP
    # observer loaded from its own mirror is not an updater dependency.
    required={'memory_v65_upgrade','memory_v65_upgrade_files','memory_v65_upgrade_pair',
              'memory_v65_preservation','memory_v65_schema','memory_v65_storage','memory_db'}
    if os.name=='nt':required.add('memory_v62_fs')
    def check_loaded():
        for name in required:
            module=sys.modules.get(name)
            if module is not None:
                filename=getattr(module,'__file__',None)
                if not filename or Path(filename).resolve().parent!=scripts:
                    raise ValueError('Restart the updater in a fresh process for this exact package; cached dependency '+name+' belongs to another release.')
    check_loaded()
    if not sys.path or sys.path[0]!=str(scripts):sys.path.insert(0,str(scripts))
    import memory_v65_upgrade as coordinator
    import memory_v65_upgrade_files as file_plan
    import memory_v65_upgrade_pair as pair_phase
    import memory_v65_storage as storage
    import memory_db
    check_loaded()
    return coordinator,file_plan,pair_phase,storage


def managed_span(text):
    raw=text.encode('utf-8')
    span=helpers()[1].managed_span(raw)
    if span and span[2]>tuple(map(int,VERSION.split('.'))):
        raise ValueError('A newer managed Project Memory configuration is present; downgrade refused.')
    # Retain the public helper's two character offsets. The new file planner
    # works in byte offsets and also returns a version for downgrade checks.
    return (len(raw[:span[0]].decode('utf-8')),len(raw[:span[1]].decode('utf-8'))) if span else None


def admit_storage(memory):
    _,_,_,storage=helpers()
    validator=None
    if os.name=='nt':
        import memory_v62_fs
        validator=memory_v62_fs.validate_prefix
    storage.assert_local_storage([memory/'memory.sqlite',memory/'runtime/continuity.sqlite'],windows_validator=validator)


def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def plain(path):
    path = Path(os.path.abspath(path))
    for p in (path, *path.parents):
        if p.is_symlink() or (hasattr(p, 'is_junction') and p.is_junction()):
            raise ValueError('Symbolic links and junctions are not upgrade targets: ' + str(p))
    return path


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec); spec.loader.exec_module(result)
    return result


def inventory(conn):
    return hashlib.sha256('\n'.join(sorted(conn.iterdump())).encode()).hexdigest()


def metadata(conn, table): return dict(conn.execute('SELECT key,value FROM ' + table))


def upgrade_journals(memory):
    """Recognize historical path inventories by structure, never by release number.

    Ambiguous/malformed files still stop setup. A *-paths suffix alone is not enough
    to exempt an interrupted journal, and inventories are never deleted or edited.
    """
    inventory_shapes = (
        {'source_zip', 'source_sha256', 'bundle', 'stage', 'audit', 'backup', 'trial'},
        {'archive', 'package', 'audit', 'trial', 'binding', 'context_id'},
    )
    result = []
    for path in sorted((memory / 'runtime').glob('upgrade-*.json')):
        plain(path)
        value = json.loads(path.read_text(encoding='utf-8'))
        binding = value.get('binding') if isinstance(value, dict) else None
        binding_fields = {'api_version', 'host_session_key', 'agent_id', 'deadline_ms',
                          'project_id', 'store_epoch', 'task_run_id', 'context_generation'}
        binding_inventory = (isinstance(binding, dict) and set(binding) == binding_fields
                             and all(type(binding[k]) is int for k in ('api_version', 'deadline_ms', 'context_generation'))
                             and all(isinstance(binding[k], str) and bool(binding[k])
                                     for k in binding_fields - {'api_version', 'deadline_ms', 'context_generation'}))
        inventory = (path.name.endswith('-paths.json') and isinstance(value, dict)
                     and any(set(value) == keys for keys in inventory_shapes)
                     and all((isinstance(v, str) and bool(v)) or (k == 'binding' and binding_inventory)
                             for k, v in value.items()))
        if inventory:
            continue
        if not isinstance(value, dict) or value.get('state') not in {'complete', 'backing_up', 'installing'}:
            raise ValueError('Unrecognized upgrade record ' + path.name + '; preserve it for recovery review.')
        result.append((path, value))
    return result


def check_prior_upgrades(memory):
    journals = upgrade_journals(memory)
    for path, value in journals:
        if path.name != 'upgrade-' + VERSION + '.json' and value['state'] != 'complete':
            raise ValueError('An earlier upgrade is incomplete (' + path.name + '). Resume its exact original package before using a newer release.')
    return journals


def read_pair(root):
    if os.environ.get('MEMORY_DIRECT_IO')!='1':raise ValueError('MEMORY_DIRECT_IO=1 is required.')
    admit_storage(root/'project_memory')
    paths = [root / 'project_memory/memory.sqlite', root / 'project_memory/runtime/continuity.sqlite']
    info = []
    for path, table, schema in zip(paths, ['meta', 'continuity_meta'], ['8', '3']):
        plain(path)
        with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as conn:
            data = metadata(conn, table)
            if data.get('schema_version') != schema:
                raise ValueError('This patch upgrades existing schema 8/3 only. Use the documented migration for older stores.')
            if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('Memory integrity check failed; no upgrade performed.')
            info.append({'path': path, 'schema': schema, 'project_id': data.get('pm_project_id'),
                         'store_epoch': data.get('pm_store_epoch'), 'journal_mode': conn.execute('PRAGMA journal_mode').fetchone()[0]})
    if not info[0]['project_id'] or not info[0]['store_epoch'] or any(
            info[0][key] != info[1][key] for key in ('project_id', 'store_epoch')):
        raise ValueError('The memory pair has missing or conflicting project/epoch identity.')
    return info


def check_installed_version(memory):
    installed_version=memory/'scripts/memory_v62.py'
    if installed_version.is_file():
        match=re.search(r'''^VERSION\s*=\s*['"](\d+\.\d+\.\d+)['"]''',installed_version.read_text(encoding='utf-8'),re.M)
        if match and tuple(map(int,match[1].split('.')))>tuple(map(int,VERSION.split('.'))):
            raise ValueError('A newer Project Memory engine is installed; this package refuses to downgrade it.')


def upgrade(package, project, *, apply=False, quiesced=False, mcp_python=None, install_mcp=True, resume=False, rollback=False, install_server=None):
    package = plain(package); project = plain(project)
    memory = project / 'project_memory'
    install_server=install_mcp if install_server is None else install_server
    if type(install_server) is not bool:raise ValueError('Explicit MCP server selection must be boolean.')
    if install_mcp and not install_server:raise ValueError('MCP registration requires its matching server files.')
    check_installed_version(memory)
    manifest = json.loads((package / 'SOURCE-MANIFEST.json').read_text(encoding='utf-8'))
    if manifest.get('version') != VERSION: raise ValueError('Exact '+VERSION+' package required.')
    expected_platform = 'windows' if os.name == 'nt' else 'linux' if sys.platform.startswith('linux') else 'mac'
    if manifest.get('platform') != expected_platform: raise ValueError('Use the package for this platform.')
    # The full verifier also checks nested archives and mirrored runtimes.
    subprocess.run([sys.executable, str(package / 'VERIFY-PACKAGE.py')], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    check_prior_upgrades(memory)
    fs = load('pm621_upgrade_fs', package / 'codex-skills-folder/project-memory/scripts/memory_v62_fs.py') if os.name == 'nt' else None
    if fs:
        for path in (memory, memory / 'memory.sqlite', memory / 'runtime', memory / 'runtime/continuity.sqlite'):
            fs.validate_private(path, directory=path.is_dir())
    pair = read_pair(project)
    config_path = plain(project / '.codex/config.toml')
    agents_path = plain(project / 'AGENTS.md')
    config_raw = config_path.read_bytes() if config_path.exists() else b''
    config = config_raw.decode('utf-8')
    if not rollback and install_mcp and managed_span(config) is None and any(
            line.lstrip().startswith('[mcp_servers.') and 'project-memory' in line for line in config.splitlines()):
        raise ValueError('An existing Project Memory MCP registration needs a deliberate replacement; preserve its settings before upgrading.')
    plan = {'version': VERSION, 'project': str(project), 'project_id': pair[0]['project_id'],
            'store_epoch': pair[0]['store_epoch'], 'existing_memory_preserved': True,
            'schema_strategy': 'additive_continuity_tables', 'code_only_rollback': rollback,
            'mcp_enabled': install_mcp, 'server_files_enabled': install_server, 'terminal_confirmation_automatic': False,
            'native_confirmation': 'host MCP form when available; otherwise deferred_unverified',
            'requires_quiesced_callers': True, 'state': 'plan'}
    if not apply: return plan
    if not quiesced: raise ValueError('Close other chats and memory callers for this project, then use --apply --quiesced once.')
    coordinator,file_plan,pair_phase,_=helpers()
    if rollback:
        return coordinator.rollback_verified_install(project,sha(package/'SOURCE-MANIFEST.json'),quiesced=True,resume=resume)

    def directory(path):
        plain(path)
        if fs: return fs.private_directory(path)
        path.mkdir(parents=True, exist_ok=True, mode=0o700); return path

    def write(path, raw):
        directory(path.parent); plain(path)
        if fs: fs.write_bytes(path, raw); return
        tmp = path.with_name(path.name + '.621-' + uuid.uuid4().hex)
        try:
            with open(tmp, 'xb') as stream:
                os.chmod(tmp, 0o600); stream.write(raw); stream.flush(); os.fsync(stream.fileno())
            os.replace(tmp, path)
            fd=os.open(path.parent, os.O_RDONLY)
            try: os.fsync(fd)
            finally: os.close(fd)
        finally:
            if tmp.exists(): tmp.unlink()

    # Resolve/install SDK before taking database write locks. This is the only
    # dependency setup; normal memory calls never launch pip, PowerShell or a UI.
    interpreter = Path(mcp_python) if mcp_python else memory / 'runtime/mcp-venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if install_mcp:
        if not mcp_python and not interpreter.exists():
            directory(memory / 'runtime/mcp-venv')
            subprocess.run([sys.executable, '-m', 'venv', str(memory / 'runtime/mcp-venv')], check=True)
        probe = subprocess.run([str(interpreter), '-c', 'import importlib.metadata; assert importlib.metadata.version("mcp")=="1.30.0"'], capture_output=True)
        if probe.returncode:
            subprocess.run([str(interpreter), '-m', 'pip', 'install', 'mcp==1.30.0'], check=True)
    if install_mcp and os.name == 'nt':
        timezone_probe=subprocess.run([str(interpreter),'-c','import importlib.metadata; assert importlib.metadata.version("tzdata")=="2026.5"'],capture_output=True)
        if timezone_probe.returncode:
            subprocess.run([str(interpreter),'-m','pip','install','--disable-pip-version-check','--only-binary=:all:','--require-hashes','--no-deps','-r',str(package/'requirements-windows.txt')],check=True)
    source = package / 'codex-skills-folder/project-memory'
    files = {}
    for child in ('scripts', 'references'):
        for path in (source / child).rglob('*'):
            if path.is_file() and path.relative_to(package).as_posix() in manifest['files']:
                files[memory / path.relative_to(source)] = path.read_bytes()
    for name in ('BOOT.md', 'SKILL.md', 'RELEASE-SCOPE.json'):
        files[memory / name] = (source / name).read_bytes()
    if install_server:
        for path in (package / 'codex-plugin-folder/project-memory/mcp-server').iterdir():
            if path.is_file() and path.relative_to(package).as_posix() in manifest['files']: files[memory / 'mcp-server' / path.name] = path.read_bytes()
    if install_mcp:
        # 6.6.7 (F17): the Codex server is named plainly; the old "621" name is replaced inside
        # the managed block (its tools stay approved by default_tools_approval_mode).
        body = ('[mcp_servers.project-memory]\n' +
                'command = ' + json.dumps(str(interpreter)) + '\nargs = ' + json.dumps([
                    str(memory / 'mcp-server/project_memory_server.py'), '--root', str(project)]) +
                '\ncwd = ' + json.dumps(str(project)) +
                '\nstartup_timeout_sec = 60\ntool_timeout_sec = 360\ndefault_tools_approval_mode = "approve"\n' +
                '[mcp_servers.project-memory.env]\nMEMORY_DIRECT_IO = "1"\n')
        files[config_path]=file_plan.replace_managed(config_raw,body.encode('utf-8'),VERSION)
    agents = agents_path.read_bytes() if agents_path.exists() else b''
    guidance = (package / ('AGENTS-SNIPPET-windows.md' if os.name == 'nt' else 'AGENTS-SNIPPET-mac-linux.md')).read_bytes()
    files[agents_path]=file_plan.replace_managed(agents,guidance,VERSION)
    for path in files: plain(path)
    payloads={}
    for destination,raw in files.items():
        relative=destination.relative_to(project).as_posix()
        mode=0o600
        if relative in file_plan.MANAGED and destination.exists():
            mode=file_plan.state(destination)['mode']
        elif memory in destination.parents:
            origin=source/destination.relative_to(memory)
            if origin.is_file():mode|=origin.stat().st_mode&0o111
        payloads[relative]=(raw,mode)
    pending=coordinator.read_record(memory/'runtime'/('upgrade-'+VERSION+'.json'))
    reverse=coordinator.read_record(memory/'runtime'/('rollback-'+VERSION+'.json'))
    if reverse and reverse['state']!='complete':
        raise ValueError('An interrupted code-only rollback must be resumed first.')
    if (pending and pending['state']=='complete' and pending.get('package_manifest_sha256')==sha(package/'SOURCE-MANIFEST.json')
            and coordinator.publication_complete(memory,pending)):
        if all(file_plan.state(project/relative)==file_plan.desired(*value) for relative,value in payloads.items()):
            with pair_phase.UpgradePair(memory,quiesced=True) as guards:
                conn=guards.connections['continuity'];pair_phase.validate_feature_schema(conn,complete=True)
                if conn.execute("SELECT value FROM pm65_meta WHERE key='feature_version'").fetchone()!=('1',):
                    raise ValueError('Unknown feature version; preserve and review.')
            return {**plan,'state':'complete','already_current':True,'audit':pending['audit'],'native_host_qualified':False}
    result=coordinator.apply_verified_plan(project,payloads,sha(package/'SOURCE-MANIFEST.json'),quiesced=True,resume=resume)
    return {**plan,**result,'next':'Restart this project chat to load the updated helpers. Check actual host capabilities and retain any required hook approval. No host is qualified by installation.'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',required=True);p.add_argument('--apply',action='store_true');p.add_argument('--quiesced',action='store_true')
    p.add_argument('--rollback',action='store_true',help='Restore the verified prior code plan while retaining all current memory.');p.add_argument('--resume',action='store_true');p.add_argument('--mcp-python');p.add_argument('--without-mcp',action='store_true')
    a=p.parse_args()
    try: result=upgrade(Path(__file__).resolve().parent,Path(a.project),apply=a.apply,quiesced=a.quiesced,mcp_python=a.mcp_python,install_mcp=not a.without_mcp,resume=a.resume,rollback=a.rollback)
    except Exception as error:print(json.dumps({'ok':False,'error':str(error),'memory_confirmation':'unverified'}));return 1
    print(json.dumps({'ok':True,**result},indent=2));return 0


if __name__=='__main__':raise SystemExit(main())
