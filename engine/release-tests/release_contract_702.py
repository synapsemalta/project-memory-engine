# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0.2: the release tree's structural contract, for whatever release the tree is.

release/verify_v620.py (behind verify_v610.py) holds a tree to this contract for the 6.2.0 release only: it pins
the 6.2.0 version strings and release scope, and byte parity between the Mac and Windows trees. Releases since
are sealed by package_engine (SOURCE-MANIFEST.json, nested archives) and checked by VERIFY-PACKAGE.py, and
Windows-only fixes live in the Windows tree only. This module checks the same things without the pins: no runtime
or packaging debris; every shipped copy of the engine identical to the engine (plugin skills, MCP servers, plugin
hooks); one release version everywhere with the documented schemas; the safety flags off (not certified, no native
qualification claim, handoff disabled); shell scripts executable, on disk and inside the nested archives; and the
shipped VERIFY-PACKAGE.py passing. A Windows tree is held to the same contract and to the Mac tree's release.
"""
import ast
import json
import os
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

FORBIDDEN_DIRS = {'__pycache__', '__MACOSX', '.venv', 'venv', '.pytest_cache', '.ruff_cache', '.mypy_cache'}
FORBIDDEN_FILES = {'.DS_Store', '.coverage', 'memory.sqlite', 'continuity.sqlite'}
FORBIDDEN_SUFFIXES = ('.pyc', '.pyo', '.swp', '-wal', '-shm', '-journal', '.io.lock', '.sqlite.lock', '.orig', '.rej')
EXECUTABLE = ('.sh', '.command')
LAUNCHERS = {'scripts/setup_embeddings.ps1', 'scripts/setup_embeddings.sh', 'scripts/checkpoint.ps1', 'scripts/checkpoint.sh'}
SERVER_ONLY = {'README.md', 'project_memory_server.py', 'pyproject.toml'}
PLUGINS = (('codex-plugin-folder', '.codex-plugin'), ('claude-plugin-folder', '.claude-plugin'))


def forbidden(parts):
    name = parts[-1]
    return (any(p in FORBIDDEN_DIRS or p.startswith('._') for p in parts) or name in FORBIDDEN_FILES
            or name.endswith(FORBIDDEN_SUFFIXES))


def constants(path):
    """Module-level literal assignments of a source file, read without running it."""
    values = {}
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                continue
            if isinstance(target, ast.Name):
                values[target.id] = value
            elif isinstance(target, ast.Tuple) and isinstance(value, tuple) and len(value) == len(target.elts):
                values.update({t.id: v for t, v in zip(target.elts, value) if isinstance(t, ast.Name)})
    return values


def files(base):
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob('*') if p.is_file()}


def check_hygiene(test, root):
    bad = []
    for path in root.rglob('*'):
        parts = path.relative_to(root).parts
        if '.git' in parts:
            continue
        if path.is_symlink() or not (path.is_file() or path.is_dir()) or forbidden(parts):
            bad.append('/'.join(parts))
    test.assertEqual(bad, [], 'runtime or packaging debris in the release tree')


def check_copies(test, root):
    canonical = root / 'codex-skills-folder/project-memory'
    engine = files(canonical)
    scripts = {name[len('scripts/'):]: data for name, data in engine.items() if name.startswith('scripts/')}
    for folder, _ in PLUGINS:
        plugin = root / folder / 'project-memory'
        skill = files(plugin / 'skills/project-memory')
        test.assertEqual(sorted(n for n in engine if n not in skill), [], folder + ': engine files missing from the plugin skill')
        test.assertEqual(sorted(n for n in skill if n not in engine and n not in LAUNCHERS), [], folder + ': plugin skill has files the engine lacks')
        test.assertEqual(sorted(n for n in engine if n in skill and skill[n] != engine[n]), [], folder + ': plugin skill differs from the engine')
        server = files(plugin / 'mcp-server')
        test.assertEqual(sorted(n for n in server if n not in scripts and n not in SERVER_ONLY), [], folder + ': MCP server has files the engine lacks')
        test.assertEqual(sorted(n for n in scripts if n not in server and 'scripts/' + n not in LAUNCHERS), [], folder + ': engine files missing from the MCP server')
        test.assertEqual(sorted(n for n in server if n in scripts and server[n] != scripts[n]), [], folder + ': MCP server copy differs from the engine')
        test.assertEqual((plugin / 'hooks/continuity_hook.py').read_bytes(), scripts['continuity_hook.py'],
                         folder + ': plugin hook differs from the engine hook')
    servers = [(root / f / 'project-memory/mcp-server/project_memory_server.py').read_bytes() for f, _ in PLUGINS]
    test.assertEqual(servers[0], servers[1], 'the two MCP servers differ')


def release_identity(test, root):
    scripts = root / 'codex-skills-folder/project-memory/scripts'
    api = constants(scripts / 'memory_v62.py')
    version = api['VERSION']
    test.assertEqual((api['API_VERSION'], api['DURABLE_VERSION'], api['CONTINUITY_VERSION']), (2, 8, 3), 'API-2 schemas')
    scope = json.loads((root / 'RELEASE-SCOPE.json').read_text(encoding='utf-8'))
    test.assertEqual(scope['release_version'], version, 'release scope version')
    test.assertEqual((scope['api_version'], scope['durable_schema'], scope['continuity_schema']), (2, 8, 3), 'release scope schemas')
    for folder, metadata in PLUGINS:
        plugin = root / folder / 'project-memory'
        test.assertEqual(json.loads((plugin / metadata / 'plugin.json').read_text(encoding='utf-8'))['version'], version, folder + ' plugin version')
        package = tomllib.loads((plugin / 'mcp-server/pyproject.toml').read_text(encoding='utf-8'))
        test.assertEqual(package['project']['version'], version, folder + ' MCP package version')
    manifest = json.loads((root / 'SOURCE-MANIFEST.json').read_text(encoding='utf-8'))
    test.assertEqual(manifest['version'], version, 'source manifest version')
    return version, scope


def check_safety(test, root, scope):
    test.assertIs(scope['certified'], False)
    test.assertIs(scope['native_host_qualified'], False)
    test.assertIs(scope['handoff_enabled'], False, 'handoff stays disabled')
    test.assertEqual(scope['qualified_profiles'], [])
    places = [root / 'codex-skills-folder/project-memory/scripts'] + [root / f / 'project-memory/mcp-server' for f, _ in PLUGINS]
    for place in places:
        qualification = place / 'handoff_qualification.json'
        if qualification.exists():
            test.assertEqual(json.loads(qualification.read_text(encoding='utf-8')).get('qualified_profiles'), [], str(qualification))


def check_executables(test, root):
    if os.name != 'nt':   # Windows files have no executable bit; the archive entries below carry it for every system
        plain = sorted(p.relative_to(root).as_posix() for p in root.rglob('*')
                       if p.is_file() and p.suffix in EXECUTABLE and 'release-tests' not in p.relative_to(root).parts
                       and not p.stat().st_mode & 0o100)
        test.assertEqual(plain, [], 'shell scripts must be executable')
    for archive in sorted(p for p in root.iterdir() if p.suffix in {'.zip', '.plugin', '.skill'}):
        with zipfile.ZipFile(archive) as z:
            names = z.namelist()
            test.assertEqual(len(names), len(set(names)), archive.name + ': duplicate member')
            test.assertIsNone(z.testzip(), archive.name + ': corrupt member')
            for entry in z.infolist():
                parts = PurePosixPath(entry.filename).parts
                test.assertFalse(entry.filename.startswith(('/', '\\')) or '..' in parts or forbidden(parts),
                                 archive.name + ': unsafe or debris member ' + entry.filename)
                if entry.filename.endswith(EXECUTABLE):
                    test.assertTrue((entry.external_attr >> 16) & 0o100, archive.name + ': not executable: ' + entry.filename)


def check_package_verifier(test, root, version):
    result = subprocess.run([sys.executable, '-B', str(root / 'VERIFY-PACKAGE.py')], capture_output=True, text=True, timeout=120)
    test.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    report = json.loads(result.stdout.strip().splitlines()[-1])
    test.assertEqual((report['integrity'], report['version']), ('verified', version), report)


def verify_release_tree(test, root):
    root = Path(root).resolve()
    check_hygiene(test, root)
    check_copies(test, root)
    version, scope = release_identity(test, root)
    check_safety(test, root, scope)
    check_executables(test, root)
    check_package_verifier(test, root, version)
    return version


def verify_windows_peer(test, root, peer):
    """The Mac tree and the Windows tree it was built with: each meets the contract, for the same release."""
    root, peer = Path(root).resolve(), Path(peer).resolve()
    mac = root if (root / 'project-memory-mac-linux.skill').exists() else peer
    windows = peer if mac is root else root
    test.assertTrue((windows / 'project-memory-windows.skill').exists(), 'no Windows tree: ' + str(windows))
    versions = [verify_release_tree(test, tree) for tree in (mac, windows)]
    test.assertEqual(versions[0], versions[1], 'the Mac and Windows trees are different releases')
    engine = lambda tree: {p.name for p in (tree / 'codex-skills-folder/project-memory/scripts').glob('*.py')}
    test.assertEqual(sorted(engine(mac) - engine(windows)), [], 'engine modules missing from the Windows tree')
