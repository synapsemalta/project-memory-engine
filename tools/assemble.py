# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Put the packages of Project Memory together from this repository, where every file is kept once.

engine/ holds the memory engine as Mac and Linux get it; engine-windows/ and engine-linux/ hold only the files that differ there
(REMOVED.txt names those a system does not get). setup/ and setup-linux/ are the same for the Setup app, panel/ is the control panel.
In a package the engine's scripts lie in five places (the skill, and twice in each plugin), because every app loads its own copy.

    python3 tools/assemble.py                 everything into build/: engine-mac, engine-windows, engine-linux, and application
                                              (Setup for this computer's system, with its tests, ready for tools/build.py)
    python3 tools/assemble.py --check         also makes the folder the Mac app is built from, and compares every file with the released ones
    python3 tools/assemble.py --compare <folder>     looks into a downloaded app (unpacked, or the folder where it is installed) and
                                              compares every file of Project Memory in it with this source
    (--out <folder> puts everything into another folder than build/)

Needs Python 3.11 or newer and nothing else. After a change of yours, --check names the files that differ from the release.
"""
import argparse
import hashlib
import io
import json
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXED = json.loads((ROOT / 'tools/release.json').read_text(encoding='utf-8'))
VERSION = FIXED['version']
SKILL = 'codex-skills-folder/project-memory/'
LAUNCHERS = {'setup_embeddings.ps1', 'setup_embeddings.sh', 'checkpoint.ps1', 'checkpoint.sh'}     # not in the servers' folders
READERS = [f'release-tests/platform-readers/{name}/memory_v65_config.py' for name in ('mac', 'windows')]
SEALS = {'SOURCE-MANIFEST.json', 'SHA256SUMS.txt'}
JUNK = {'__pycache__', '.pytest_cache', '.DS_Store', '.git'}
LABELS = {'mac': 'MAC', 'windows': 'WINDOWS', 'linux': 'LINUX'}
FOR_TESTS_ONLY = ('tests/', 'tools/prepare_codex_test_helper.py', 'tools/sign_windows.ps1', 'tools/windows-installer.iss', 'tools/app-icon.ico', 'tools/linux_package.py')


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.read_bytes()).hexdigest()


def files(root):
    return sorted(p for p in root.rglob('*') if p.is_file() and not JUNK & set(p.relative_to(root).parts) and p.suffix != '.pyc')


def lay(source, target):
    """Copy a folder of the repository into a package, keeping which files are programs."""
    for path in files(source):
        if path.name == 'REMOVED.txt':
            for name in path.read_text(encoding='utf-8').split('\n'):
                if name:
                    (target / name).unlink()
            continue
        place = target / path.relative_to(source)
        place.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, place)
        place.chmod(0o755 if path.suffix in {'.sh', '.command'} else 0o644)


def dump(path, value, **how):
    path.write_text(json.dumps(value, indent=2, **how) + '\n', encoding='utf-8')


def pack(archive, members, date):
    """A zip with the same bytes for the same files: sorted names, one date, one kind of permission."""
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as out:
        for name, path in members:
            info = zipfile.ZipInfo(name, date_time=tuple(date))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if path.suffix in {'.sh', '.command'} else 0o100644) << 16
            out.writestr(info, path.read_bytes())


def engine(system, out):
    """One system's engine package: the files, their copies in the two plugins, the packed plugins and the seal."""
    if out.exists():
        shutil.rmtree(out)
    lay(ROOT / 'engine', out)
    if system != 'mac':
        lay(ROOT / ('engine-' + system), out)
    for path in files(out / SKILL):
        name = path.relative_to(out / SKILL).as_posix()
        script = name.removeprefix('scripts/') if name.startswith('scripts/') else None
        for plugin in ('codex', 'claude'):
            home = out / f'{plugin}-plugin-folder/project-memory'
            places = [home / 'skills/project-memory' / name]
            if script and script not in LAUNCHERS:
                places.append(home / 'mcp-server' / script)
            if script == 'continuity_hook.py':
                places.append(home / 'hooks' / script)
            for place in places:
                place.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, place)
    for reader in READERS:
        shutil.copy2(out / SKILL / 'scripts/memory_v65_config.py', out / reader)
    fixed = FIXED['packages'][system]
    for archive, folder in fixed['archives'].items():
        pack(out / archive, [(p.relative_to(out / folder).as_posix(), p) for p in sorted((out / folder).rglob('*')) if p.is_file()], FIXED['engine_date'])
    listed = lambda: [p for p in files(out) if p.name not in SEALS]      # noqa: E731
    stamps = dict(fixed['candidate'])
    for key in ('version_stamped_files', 'feature_stamped_files'):
        stamps[key] = {name: sha(out / name) for name in stamps[key]}
    stamps['parser_fixtures'] = {name: {'sha256': sha(out / name), 'source': source} for name, source in stamps['parser_fixtures'].items()}
    stamps['source_files'] = {p.relative_to(out).as_posix(): sha(p) for p in listed() if p.name != 'S8-CANDIDATE.json'}
    dump(out / 'S8-CANDIDATE.json', stamps, sort_keys=True)
    dump(out / 'SOURCE-MANIFEST.json', dict(fixed['manifest'], files={p.relative_to(out).as_posix(): sha(p) for p in listed()}), sort_keys=True)
    sums = sorted(listed() + [out / 'SOURCE-MANIFEST.json'], key=lambda p: p.relative_to(out).as_posix())
    (out / 'SHA256SUMS.txt').write_text(''.join(f'{sha(p)}  {p.relative_to(out).as_posix()}\n' for p in sums), encoding='utf-8')


def application(system, engines, app, tests):
    """Setup's source folder for one system, with the engines packed into it. The Mac and Windows app are one source."""
    kind = 'linux' if system == 'linux' else 'mac'
    if app.exists():
        shutil.rmtree(app)
    lay(ROOT / 'setup', app)
    if kind == 'linux':
        lay(ROOT / 'setup-linux', app)
    if not tests:
        for path in files(app):
            if path.relative_to(app).as_posix().startswith(FOR_TESTS_ONLY):
                path.unlink()
        shutil.rmtree(app / 'tests', ignore_errors=True)
    own = engines['linux' if kind == 'linux' else 'mac']
    for folder, names in FIXED['engine_modules'].items():        # Setup runs these before any engine is installed
        for name in names:
            shutil.copy2(own / SKILL / 'scripts' / name, app / folder / name)
    subprocess.run([sys.executable, '-B', str(ROOT / 'panel/build.py'), str(app / 'panel')], check=True, stdout=subprocess.DEVNULL)
    adapter_path = app / 'cowork-server/ADAPTER-MANIFEST.json'
    adapter = json.loads(adapter_path.read_text(encoding='utf-8'))
    for name in adapter['source_bindings']:
        adapter['source_bindings'][name] = sha(app / 'cowork-server' / name)
    body = {key: value for key, value in adapter.items() if key != 'sha256'}
    adapter['sha256'] = sha(json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode())
    dump(adapter_path, adapter, ensure_ascii=False)
    (app / 'payloads').mkdir(exist_ok=True)
    release = json.loads((app / 'release.json').read_text(encoding='utf-8'))
    release['payloads'] = {}
    for name in ('mac', 'windows', 'linux')[:3 if kind == 'linux' else 2]:
        root = f'{LABELS[name]}_Project_Memory_{VERSION}'
        archive = app / 'payloads' / (root + '.zip')
        pack(archive, [(f'{root}/{p.relative_to(engines[name]).as_posix()}', p) for p in files(engines[name])], FIXED['setup_date'])
        release['payloads'][name] = {'file': archive.name, 'root': root, 'sha256': sha(archive)}
    dump(app / 'release.json', release)
    listed = {p.relative_to(app).as_posix(): sha(p) for p in files(app) if p.name != 'APPLICATION-CANDIDATE.json'}
    candidate = dict(FIXED['applications'][kind], files=listed, source_files={'installer/' + k: v for k, v in listed.items() if not k.startswith('payloads/')})
    candidate['engine_candidates'] = {name: dict(item, manifest_sha256=sha(engines[name] / 'SOURCE-MANIFEST.json')) for name, item in candidate['engine_candidates'].items()}
    dump(app / 'APPLICATION-CANDIDATE.json', candidate, sort_keys=True)


def contents(path):
    """What a packed file holds, whatever packed it: two programs may squeeze the same files differently."""
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as archive:
        return sha('\n'.join(sorted(f'{name} {inner(name, archive.read(name))}' for name in archive.namelist())).encode())


PACKED, DEPENDS = ('.zip', '.plugin', '.skill'), {'SOURCE-MANIFEST.json', 'SHA256SUMS.txt', 'S8-CANDIDATE.json', 'APPLICATION-CANDIDATE.json', 'release.json'}


def inner(name, data):
    last = name.rsplit('/', 1)[-1]
    if last in DEPENDS:
        return 'a list of fingerprints'
    if last.endswith(PACKED):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return sha('\n'.join(sorted(f'{n} {inner(n, archive.read(n))}' for n in archive.namelist())).encode())
    return sha(data)


def fingerprints(folder):
    """{file: (its bytes, what it says)}. A list of fingerprints says nothing of its own: it follows from the files."""
    found = {}
    for path in files(folder):
        name = path.relative_to(folder).as_posix()
        found[name] = [sha(path), '-' if path.name in DEPENDS else contents(path) if path.name.endswith(PACKED) else sha(path)]
    return found


def compare(folder, out, engines):
    """A downloaded app beside this source. Setup's own programs, the control panel and the packed engines lie in the app as they are; only
    the window's starter (main.py) is packed together with Python."""
    found = sorted({path.parent.resolve() for path in folder.rglob('release.json') if (path.parent / 'payloads').is_dir()}, key=lambda p: len(p.parts))
    if not found:
        raise SystemExit(f'No Project Memory app in {folder}. On a Mac give the folder that holds "Project Memory Setup.app", on Windows the '
                         'folder where Setup is installed, on Linux the unpacked folder.')
    inside = found[0]
    kind = 'linux' if any(path.name.startswith('LINUX_') for path in (inside / 'payloads').iterdir()) else 'mac'
    source = out / 'compare'
    application(kind, engines, source, tests=False)
    same, differ, missing = 0, [], []
    for path in files(source):
        name = path.relative_to(source).as_posix()
        if (inside / name).is_file():
            if (inside / name).read_bytes() == path.read_bytes() or (name.endswith(PACKED) and contents(inside / name) == contents(path)):
                same += 1
            else:
                differ.append(name)
        elif name.startswith(('payloads/', 'panel/', 'pmsetup/', 'cowork-server/', 'search-server/')) and not name.endswith('.md'):
            missing.append(name)
    print(f'{same} files of Project Memory in {inside} are the ones this source makes.')
    if differ or missing:
        print(f'{len(differ)} differ and {len(missing)} are not there:', *(differ + missing)[:60], sep='\n  ')
    return 1 if differ or missing else 0


def main():
    if sys.version_info < (3, 11):
        raise SystemExit('This needs Python 3.11 or newer; this is ' + platform.python_version() + '.')
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--compare', type=Path, metavar='FOLDER')
    parser.add_argument('--out', type=Path, default=ROOT / 'build')
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    engines = {name: out / ('engine-' + name) for name in LABELS}
    for name, folder in engines.items():
        engine(name, folder)
    if args.compare:
        return compare(args.compare.resolve(), out, engines)
    here = {'Darwin': 'mac', 'Windows': 'windows'}.get(platform.system(), 'linux')
    application(here, engines, out / 'application', tests=True)
    print(f'Project Memory {VERSION}: three engines and Setup for this computer are in {out}')
    if not args.check:
        return 0
    download = out / f'Project_Memory_{VERSION}_Setup_Build'
    application('mac', engines, download / 'application', tests=False)
    shutil.copyfile(ROOT / 'tools/BUILD-SETUP-APP.command', download / 'BUILD-SETUP-APP.command')
    (download / 'BUILD-SETUP-APP.command').chmod(0o755)
    application('linux', engines, out / 'application-linux', tests=False)
    released = json.loads((ROOT / 'tools/released.json').read_text(encoding='utf-8'))
    same = total = 0
    differ = []
    for name, folder in (('engine-mac', engines['mac']), ('engine-windows', engines['windows']), ('engine-linux', engines['linux']),
                         ('mac-download', download), ('application-linux', out / 'application-linux')):
        now, then = fingerprints(folder), released[name]
        for file in sorted(set(now) | set(then)):
            total += 1
            if file not in now or file not in then:
                differ.append(f'{name}/{file}: ' + ('missing' if file not in now else 'new'))
            elif now[file][1] != then[file][1]:
                differ.append(f'{name}/{file}: changed')
            same += file in now and file in then and now[file][0] == then[file][0]
    if differ:
        print(f'{len(differ)} of {total} files differ from the released {VERSION}:', *differ[:60], sep='\n  ')
        return 1
    print(f'All {total} files are the released ones' + (', byte for byte.' if same == total else
          f': {same} byte for byte, {total - same} with the same contents (lists of fingerprints, or files packed by another version of Python).'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
