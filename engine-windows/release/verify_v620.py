#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Strict source, nested and exact-outer verification for a scoped 6.2 review candidate; certification is fail-closed."""
from __future__ import annotations
import argparse,ast,hashlib,importlib.util,io,json,os,stat,sys,zipfile
from pathlib import Path,PurePosixPath
ROOT=Path(__file__).resolve().parents[1]
FIXED=(2026,9,12,0,0,0)
MODULES=('memory_db.py', 'memory_v61.py', 'memory_v61_adapter.py', 'memory_v61_hook.py', 'memory_v61_schema.py', 'memory_v62.py', 'memory_v62_fs.py', 'memory_v62_actions.py', 'memory_v62_admin.py', 'memory_v62_bootstrap.py', 'memory_v62_checkpoint.py', 'memory_v62_commit.py', 'memory_v62_completion.py', 'memory_v62_context.py', 'memory_v62_handoff.py', 'memory_v62_hook_control.py', 'memory_v62_offline_stage.py', 'memory_v62_phase.py', 'memory_v62_promotion.py', 'memory_v62_reads.py', 'memory_v62_reconcile.py', 'memory_v62_recovery.py', 'memory_v62_requests.py', 'memory_v62_restore_notice.py', 'memory_v62_routes.py', 'memory_v62_schema.py', 'memory_v62_sources.py', 'memory_v62_transfer.py')
IGNORED_DIRS={'.git','validation'}
FORBIDDEN_DIRS={'__pycache__','__MACOSX','.venv','venv','.pytest_cache','.ruff_cache','.mypy_cache','backups'}
FORBIDDEN_FILES={'.DS_Store','.coverage','memory.sqlite','continuity.sqlite'}

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def load(path):
 spec=importlib.util.spec_from_file_location('release_loaded_'+path.stem,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def reject(message):raise ValueError(message)

def forbidden(parts):
 return any(p in FORBIDDEN_DIRS or p.startswith('._') for p in parts) or parts[-1] in FORBIDDEN_FILES or parts[-1].endswith(('.pyc','.pyo','.swp','-wal','-shm','-journal','.io.lock','.sqlite.lock'))

def source_paths(root):
 return sorted(p for p in root.rglob('*') if p.is_file() and not any(x in IGNORED_DIRS for x in p.relative_to(root).parts) and p.name not in {'SOURCE-MANIFEST.json','SHA256SUMS.txt','TEST-REPORT.json','RELEASE-VERIFICATION.md'} and p.suffix not in {'.zip','.skill','.plugin','.sha256'} and not forbidden(p.relative_to(root).parts))

def source_hashes(root):return {p.relative_to(root).as_posix():sha(p) for p in source_paths(root)}

def archive_check(data,outer=False):
 names={}
 with zipfile.ZipFile(io.BytesIO(data)) as z:
  if z.testzip() is not None:reject('Archive CRC failure')
  for entry in z.infolist():
   name=entry.filename;parts=PurePosixPath(name).parts
   if not parts or name.startswith(('/','\\')) or '\\' in name or any(p in {'.','..'} or ':' in p for p in parts):reject('Unsafe archive path: '+name)
   if name in names:reject('Duplicate archive member: '+name)
   if forbidden(parts):reject('Forbidden archive metadata/runtime file: '+name)
   mode=entry.external_attr>>16
   if stat.S_IFMT(mode)!=(stat.S_IFDIR if entry.is_dir() else stat.S_IFREG):reject('Archive special file or incorrect type: '+name)
   expected=0o755 if entry.is_dir() or name.endswith(('.sh','.command')) else 0o644
   if stat.S_IMODE(mode)!=expected:reject('Archive mode mismatch: '+name)
   if entry.date_time!=FIXED:reject('Non-deterministic timestamp: '+name)
   payload=z.read(name);names[name]=payload
   if not entry.is_dir() and name.endswith(('.zip','.skill','.plugin')):archive_check(payload)
 return names

def verify_structural(root,platform,peer=None):
 for p in root.rglob('*'):
  rel=p.relative_to(root)
  if '.git' in rel.parts:continue
  if p.is_symlink() or not (p.is_file() or p.is_dir()) or forbidden(rel.parts):reject('Forbidden disk entry: '+str(rel))
 canonical=root/'codex-skills-folder/project-memory/scripts'
 for name in MODULES:
  expected=(canonical/name).read_bytes();ast.parse(expected)
  for folder in ['codex-plugin-folder','claude-plugin-folder']:
   for tail in ['skills/project-memory/scripts','mcp-server']:
    if (root/folder/'project-memory'/tail/name).read_bytes()!=expected:reject('Source copy drift: '+folder+'/'+tail+'/'+name)
 core=load(canonical/'memory_v61.py')
 if (core.VERSION,core.DURABLE_VERSION,core.CONTINUITY_VERSION)!=('6.1.0',7,2):reject('Software/schema mismatch')
 api2=load(canonical/'memory_v62.py')
 if (api2.VERSION,api2.API_VERSION,api2.DURABLE_VERSION,api2.CONTINUITY_VERSION)!=('6.2.0',2,8,3):reject('API-2 software/schema mismatch')
 for folder,metadata in [('codex-plugin-folder','.codex-plugin'),('claude-plugin-folder','.claude-plugin')]:
  if json.loads((root/folder/'project-memory'/metadata/'plugin.json').read_text()).get('version')!='6.2.0':reject('Plugin metadata mismatch')
 hooks=(canonical/'continuity_hook.py').read_bytes()
 for folder in ['codex-plugin-folder','claude-plugin-folder']:
  for tail in ['hooks','skills/project-memory/scripts']:
   if (root/folder/'project-memory'/tail/'continuity_hook.py').read_bytes()!=hooks:reject('Hook drift')
  if (root/folder/'project-memory/skills/project-memory/SKILL.md').read_bytes()!=(root/'codex-skills-folder/project-memory/SKILL.md').read_bytes():reject('Skill drift')
 facade=root/'codex-plugin-folder/project-memory/mcp-server/project_memory_server.py'
 if facade.read_bytes()!=(root/'claude-plugin-folder/project-memory/mcp-server/project_memory_server.py').read_bytes():reject('Facade drift')
 builder=load(root/'release/build_release.py');builder.validate_platform_source(platform,root)
 # Frozen historical fixtures use the publisher hashes retained in the original verifier.
 old=load(root/'release/legacy_verify_package_604.py')
 for name,digest in old.LEGACY_FIXTURE_HASHES.items():
  if sha(root/'release-tests/fixtures'/name)!=digest:reject('Historical fixture changed: '+name)
 standalone=root/f'project-memory-{platform}.skill'
 other=root/('project-memory-windows.skill' if platform=='mac-linux' else 'project-memory-mac-linux.skill')
 if other.exists():reject('Wrong-platform standalone skill is present')
 artifacts=[standalone,root/'project-memory.plugin',root/'project-memory-claude-code.zip']
 sums=dict(line.split('  ',1)[::-1] for line in (root/'SHA256SUMS.txt').read_text().splitlines() if line)
 for artifact in artifacts:
  if sums.get(artifact.name)!=sha(artifact):reject('Nested artifact digest mismatch: '+artifact.name)
  archive=archive_check(artifact.read_bytes())
  source=(root/'codex-skills-folder/project-memory') if artifact==standalone else (root/'claude-plugin-folder/project-memory')
  wrong='scripts/checkpoint.ps1' if platform=='mac-linux' else 'scripts/checkpoint.sh'
  expected={p.relative_to(source).as_posix():p.read_bytes() for p in source.rglob('*') if p.is_file() and not (artifact==standalone and p.relative_to(source).as_posix()==wrong)}
  observed={k:v for k,v in archive.items() if not k.endswith('/')}
  if observed!=expected:reject('Nested archive differs from exact source tree: '+artifact.name)
 if artifacts[1].read_bytes()!=artifacts[2].read_bytes():reject('Claude import archives differ')
 manifest=json.loads((root/'SOURCE-MANIFEST.json').read_text())
 if manifest['sources']!=source_hashes(root):reject('Source manifest does not match the current bytes')
 if peer:
  a=source_hashes(root);b=source_hashes(peer)
  # Shared product, test, reference and release code has exact byte parity. Platform launchers differ.
  common=[n for n in a if n.startswith(('release/','release-tests/')) or n.startswith('codex-skills-folder/project-memory/') and not n.endswith(('setup_embeddings.sh','setup_embeddings.ps1')) or n.startswith(('codex-plugin-folder/','claude-plugin-folder/')) and not n.endswith(('setup_embeddings.sh','setup_embeddings.ps1')) or n=='VERIFY-PACKAGE.py']
  for name in common:
   if b.get(name)!=a[name]:reject('Cross-platform source mismatch: '+name)
 scope=json.loads((root/'RELEASE-SCOPE.json').read_text())
 if scope['release_version']!='6.2.0' or scope['certified'] is not False or scope['live_install_authorized'] is not False or scope['handoff_default'] is not False:reject('Unsupported release/activation claim')
 if (manifest['release_version'],manifest['target_platform'])!=('6.2.0',platform):reject('Manifest release identity mismatch')
 for path in [canonical,root/'codex-plugin-folder/project-memory/mcp-server',root/'claude-plugin-folder/project-memory/mcp-server']:
  if json.loads((path/'handoff_qualification.json').read_text()).get('qualified_profiles')!=[]:reject('Unexpected handoff qualification')
 for folder in ['codex-plugin-folder','claude-plugin-folder']:
  import tomllib
  package=tomllib.loads((root/folder/'project-memory/mcp-server/pyproject.toml').read_text())
  if package['project']['version']!='6.2.0':reject('MCP package version mismatch')
  for name in MODULES:
   if name not in package['tool']['hatch']['build']['targets']['wheel']['only-include']:reject('MCP wheel omits runtime module: '+name)
 return {'structural_pass':True,'target_platform':platform,'source_files':len(manifest['sources']),'nested_archives':3}

def verify_outer(root,path):
 sidecar=Path(str(path)+'.sha256')
 if not sidecar.exists() or sidecar.read_text().strip()!=sha(path)+'  '+path.name:reject('Missing or invalid detached outer digest')
 archive=archive_check(path.read_bytes(),outer=True)
 expected={root.name+'/'+p.relative_to(root).as_posix():p.read_bytes() for p in root.rglob('*') if p.is_file() and '.git' not in p.relative_to(root).parts}
 actual={k:v for k,v in archive.items() if not k.endswith('/')}
 if actual!=expected:reject('Exact outer archive differs from verified release tree')
 return {'outer_sha256':sha(path),'outer_files':len(actual)}

def main(argv=None):
 p=argparse.ArgumentParser()
 p.add_argument('--platform',required=True,choices=['mac-linux','windows'])
 p.add_argument('--review',action='store_true')
 p.add_argument('--structural-only',action='store_true')
 p.add_argument('--peer-root',type=Path)
 p.add_argument('--outer',type=Path)
 a=p.parse_args(argv)
 try:
  result=verify_structural(ROOT,a.platform,a.peer_root)
  if a.outer:result.update(verify_outer(ROOT,a.outer.resolve()))
  scope=json.loads((ROOT/'RELEASE-SCOPE.json').read_text())
  result.update(certified=False,review_candidate=True,pending=scope['pending'])
  if not (a.review or a.structural_only):
   reject('Certification refused: current native, platform and full M5 qualification are pending')
  print(json.dumps(result,indent=2));return 0
 except (ValueError,KeyError,OSError,AssertionError,zipfile.BadZipFile) as e:
  print('VERIFICATION FAILED: '+str(e),file=sys.stderr);return 1
if __name__=='__main__':raise SystemExit(main())
