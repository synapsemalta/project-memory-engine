# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Build on each target OS. The payload and private interpreter travel together."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import threading
import tempfile
import time
import importlib.metadata

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pmsetup.downloads import download, extract_archive
from pmsetup.system import digest, write_json
from pmsetup import VERSION, ENGINE_VERSION, APPLICATION_FILES, RUNTIME_REQUIREMENTS, RUNTIME_PROBE
sys.path.insert(0, str(ROOT/'tools'))
import mac_readme
import linux_package


def checked(args, **kwargs):
    subprocess.run([str(x) for x in args], check=True, **kwargs)


def runtime():
    system = platform.system()
    chip = 'arm64' if platform.machine().lower() in ('arm64','aarch64') else 'x64'
    # 8.0.5 for Linux: linux-x64 or linux-arm64, one build on each chip.
    key = ('mac-' + chip if system == 'Darwin' else 'linux-' + chip if system == 'Linux' else 'windows-x64')
    if system not in ('Darwin', 'Windows', 'Linux'):
        raise SystemExit('Build on macOS, Windows or Linux; cross-compilation does not qualify a target.')
    manifest = json.loads((ROOT/'release.json').read_text()); entry = manifest['runtimes'][key]
    cache = ROOT/'.runtime'; cache.mkdir(exist_ok=True)
    last = [0]
    def progress(stage, message, percent):
        if time.monotonic() - last[0] > 5 or percent == 100:
            print(message, flush=True); last[0] = time.monotonic()
    archive = download(entry['url'], cache/entry['file'], entry['sha256'], progress, threading.Event())
    if not (cache/'python').exists():
        staging = cache/'extract'
        if staging.exists(): shutil.rmtree(staging)
        extract_archive(archive, staging)
        os.replace(staging/'python', cache/'python'); staging.rmdir()
    python = cache/'python'/('python.exe' if system == 'Windows' else 'bin/python3')
    wheels = cache/'python/wheels'; wheels.mkdir(exist_ok=True)
    checked([python,'-m','pip','download','--only-binary=:all:','--dest',wheels,*RUNTIME_REQUIREMENTS])
    checked([python,'-m','pip','install','--no-index','--find-links',wheels,*RUNTIME_REQUIREMENTS])
    checked([python,'-c',"import mcp,sqlite3; sqlite3.connect(':memory:').execute('CREATE VIRTUAL TABLE t USING fts5(body)')"])
    # 6.6.7 (F48): the probe Install / update runs, with the activation helper from this source
    # tree: a private Python that cannot load everything the helper needs stops the build here.
    checked([python,'-I','-B','-c',RUNTIME_PROBE,ROOT])
    freeze=subprocess.check_output([python,'-m','pip','freeze'],text=True)
    (cache/'python/PACKAGED-DEPENDENCIES.txt').write_text(freeze)
    write_json(cache/'python/WHEEL-MANIFEST.json',{p.name:digest(p) for p in wheels.glob('*.whl')})
    return key


def bundled_data_files():
    # 6.7.4: the Help menu also shows the Terms of Use and the third-party notices.
    values=['release.json','payloads','pmsetup','assets',*APPLICATION_FILES,'docs/USER-GUIDE.md',
            'docs/TERMS-OF-USE.md','docs/THIRD-PARTY-NOTICES.md','docs/LICENSE.txt','docs/NOTICE.txt']
    return [(ROOT/value,value if (ROOT/value).is_dir() else str(Path(value).parent)) for value in values]


def verify_frozen(artifact,dist):
    """A real frozen startup check in disposable settings, before packaging."""
    mac=platform.system()=='Darwin'
    executable=artifact/('Contents/MacOS/Project Memory Setup' if mac else 'Project Memory Setup' if platform.system()=='Linux'
                         else 'Project Memory Setup.exe')
    report=dist/'SELF-TEST.json'
    if mac:checked(['codesign','--verify','--deep','--strict',artifact])
    with tempfile.TemporaryDirectory(prefix='pm-frozen-selftest-') as temporary:
        checked([executable,'--self-test','--data-dir',Path(temporary)/'setup',
                 '--self-test-report',report],env={**os.environ,'QT_QPA_PLATFORM':'offscreen'},timeout=90)
    result=json.loads(report.read_bytes())
    if not (result.get('ok') is True and result.get('product')==VERSION and result.get('engine')==ENGINE_VERSION):
        raise RuntimeError('The frozen candidate did not pass its exact-version startup check.')
    # A successful process exit alone does not prove bundle preservation: a
    # Python runtime without -B can change signed bytecode during startup.
    if mac:checked(['codesign','--verify','--deep','--strict',artifact])
    return result


def sign_windows(files, dist, name):
    """6.7.0 Windows build 2: sign Project Memory's own executables (self-signed unless a
    certificate is supplied; see tools/sign_windows.ps1). Returns the signing report."""
    listing=dist/(name+'-files.txt');listing.write_text('\n'.join(str(f) for f in files)+'\n',encoding='utf-8')
    report=dist/(name+'.json')
    checked(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',ROOT/'tools/sign_windows.ps1',
             '-FileList',listing,'-Report',report,'-PublicCertificate',dist/'Project-Memory-signing-certificate.cer'])
    listing.unlink()
    return json.loads(report.read_text(encoding='utf-8-sig'))


def build():
    key = runtime()
    cmd = [sys.executable,'-m','PyInstaller','--clean','--noconfirm','--windowed','--onedir',
           '--name','Project Memory Setup','--osx-bundle-identifier','com.projectmemory.setup']
    if platform.system()=='Windows':
        version_file=ROOT/'build/windows-version.txt';version_file.parent.mkdir(exist_ok=True)
        version_tuple=tuple(int(v) for v in VERSION.split('.'))+(0,)
        version_file.write_text(f"VSVersionInfo(ffi=FixedFileInfo(filevers={version_tuple!r},prodvers={version_tuple!r},mask=0x3f,flags=0x0,OS=0x40004,fileType=0x1,subtype=0x0,date=(0,0)),kids=[StringFileInfo([StringTable('040904B0',[StringStruct('FileDescription','Project Memory Setup'),StringStruct('ProductName','Project Memory'),StringStruct('FileVersion','{VERSION}'),StringStruct('ProductVersion','{VERSION}')])]),VarFileInfo([VarStruct('Translation',[1033,1200])])])",encoding='utf-8')
        cmd+=['--version-file',str(version_file)]
    if platform.system()=='Linux':
        # Setup unpacks Ollama's .tar.zst download with zstandard (its C backend is imported by name).
        cmd+=['--hidden-import','zstandard','--hidden-import','zstandard.backend_c']
    for source,destination in bundled_data_files():
        cmd += ['--add-data', f'{source}{os.pathsep}' + destination]
    cmd += [str(ROOT/'main.py')]
    checked(cmd,cwd=ROOT)
    dist=ROOT/'dist'
    if platform.system()=='Darwin':
        artifact=dist/'Project Memory Setup.app'; resources=artifact/'Contents/Resources'
        plist=artifact/'Contents/Info.plist';metadata=plistlib.loads(plist.read_bytes())
        metadata.update(CFBundleShortVersionString=VERSION,CFBundleVersion=VERSION)
        plist.write_bytes(plistlib.dumps(metadata))
        licenses(resources)
        shutil.copytree(ROOT/'.runtime/python',resources/'runtime/python',symlinks=True)
        (artifact/'Contents/Frameworks/runtime').symlink_to('../Resources/runtime',target_is_directory=True)
        # Ad-hoc signing is for local development only. Distribution signing and
        # notarization are a distinct release gate, never reported as completed here.
        checked(['codesign','--force','--deep','--sign','-',artifact])
        self_test=verify_frozen(artifact,dist)
        archive=dist/f'Project-Memory-{VERSION}-{key}-candidate.zip'
        # 6.7.2: testers unzip one folder with a fixed name holding the app and READ ME FIRST - Mac.txt,
        # so the note's Terminal line works as written (the app is not notarized yet).
        tester=dist/'tester';package=tester/mac_readme.FOLDER
        if tester.exists():shutil.rmtree(tester)
        package.mkdir(parents=True)
        checked(['ditto',artifact,package/artifact.name])
        note=mac_readme.text(VERSION,key)
        (package/mac_readme.NAME).write_text(note,encoding='utf-8');(dist/mac_readme.NAME).write_text(note,encoding='utf-8')
        checked(['ditto','-c','-k','--sequesterRsrc','--keepParent',package,archive])
        shutil.rmtree(tester)
    elif platform.system()=='Linux':
        # 8.0.5 for Linux: one folder per chip. The libraries every Linux desktop has are taken out (the system's own
        # copies are used), Setup's own Python goes in, the newest C library any file asks for is checked against
        # what the start script and the note promise, then the frozen startup check runs and the folder is packed.
        # tools/linux_package.py combine puts both chips' archives into the one download.
        artifact=dist/'Project Memory Setup';internal=artifact/'_internal'
        licenses(internal)
        removed=linux_package.strip(internal)
        shutil.copytree(ROOT/'.runtime/python',internal/'runtime/python',symlinks=True)
        glibc=linux_package.glibc_report(artifact,key)
        if not glibc['within_floor']:
            raise RuntimeError(f"The {key} build needs glibc {glibc['glibc']} ({glibc['glibc_needed_by']}), newer than "
                               f"{glibc['floor']}, the oldest its start script admits.")
        self_test=verify_frozen(artifact,dist)
        archive=linux_package.write_tar(dist/f'Project-Memory-{VERSION}-{key}-candidate.tar.gz',[(artifact,artifact.name)])
        linux={'key':key,'chip':linux_package.CHIPS[key],'removed_system_libraries':removed,'glibc':glibc}
    else:
        artifact=dist/'Project Memory Setup'
        licenses(artifact/'_internal')
        shutil.copytree(ROOT/'.runtime/python',artifact/'_internal/runtime/python',symlinks=True)
        # Signed before the startup check, so the check runs the signed program. Only our own
        # program: the private Python keeps its upstream bytes (Setup checks them).
        signing={'app':sign_windows([artifact/'Project Memory Setup.exe'],dist,'SIGNING-APP')}
        self_test=verify_frozen(artifact,dist)
        archive=Path(shutil.make_archive(str(dist/f'Project-Memory-{VERSION}-{key}-candidate'),'zip',dist,artifact.name))
        iscc=shutil.which('ISCC.exe') or r'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
        if Path(iscc).exists():
            checked([iscc,'/DProductVersion='+VERSION,str(ROOT/'tools/windows-installer.iss')],cwd=ROOT)
            installer=dist/f'Project-Memory-{VERSION}-Windows-Setup-candidate.exe'
            signing['installer']=sign_windows([installer],dist,'SIGNING-INSTALLER')
    report={'product_version':VERSION,'platform':platform.platform(),
       'artifact':str(artifact),'archive':archive.name,'archive_sha256':digest(archive),
       'runtime_bundled':True,'frozen_self_test':self_test,'signature_checked_after_self_test':platform.system()=='Darwin',
       'distribution_signed':False,'full_native_host_qualified':False}
    if platform.system()=='Linux':
        report['linux']=linux
    if platform.system()=='Windows':
        report['signing']=signing
        report['distribution_signed']=all(part.get('trusted_by_windows') is True for part in signing.values())
    write_json(dist/'BUILD-REPORT.json',report)
    print(archive,flush=True)


def licenses(destination):
    notices=destination/'THIRD-PARTY-LICENSES';notices.mkdir(parents=True,exist_ok=True)
    summary=[]
    for distribution in importlib.metadata.distributions():
        name=distribution.metadata.get('Name','unknown')
        summary.append(f'{name} {distribution.version}')
        for item in distribution.files or []:
            parts=str(item).lower()
            if '.dist-info' not in parts or not any(x in parts for x in ('license','copying','notice')):continue
            source=distribution.locate_file(item)
            if source.is_file():
                target=notices/name/Path(item).name;target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(source,target)
    (notices/'PACKAGES.txt').write_text('\n'.join(sorted(summary))+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--runtime-only',action='store_true');a=p.parse_args()
    runtime() if a.runtime_only else build()
