# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Local Codex discovery and bounded app-server transport. No chats are started."""
from __future__ import annotations
import contextlib
import json
import os
from pathlib import Path
import platform
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid

from .downloads import download, extract_archive
from .system import SetupError, Cancelled, digest, plain, read_json, write_json, run, replace_with_retry

MAX_RESPONSE = 4 * 1024 * 1024


class CodexClient:
    """Use a dedicated local stdio process, never the user's running chat daemon."""
    def __init__(self, executable, config_home, *, cwd=None, timeout=18, cancel=None):
        self.executable = Path(executable)
        self.config_home = Path(config_home).resolve()
        self.cwd = Path(cwd or self.config_home.parent).resolve()
        self.timeout = timeout
        self.cancel = cancel or threading.Event()
        self.messages = queue.Queue(maxsize=64)
        self.serial = 0
        self.process = None

    def __enter__(self):
        # CODEX_HOME is deliberately scoped to this child process. Tests provide
        # disposable homes; the product uses the exact selected user's Codex home.
        env = dict(os.environ, CODEX_HOME=str(self.config_home))
        for name in ('CODEX_THREAD_ID', 'CODEX_INTERNAL_THREAD_ID'):
            env.pop(name, None)
        try:
            self.process = subprocess.Popen([str(self.executable), 'app-server', '--stdio'],
                cwd=self.cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0)
            threading.Thread(target=self._reader, daemon=True).start()
            self.call('initialize', {'clientInfo': {'name':'project_memory_setup', 'version':'6.4.2'},
                                     'capabilities': {'experimentalApi':True, 'explicitGatewayOauth':True}})
            self._send({'method':'initialized', 'params':{}})
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise

    def _reader(self):
        try:
            while self.process and self.process.stdout:
                line = self.process.stdout.readline(MAX_RESPONSE + 1)
                if not line:
                    self.messages.put_nowait(None); return
                if len(line) > MAX_RESPONSE:
                    raise ValueError('Response too large')
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise ValueError('Unexpected response')
                # Keep responses, errors and server requests, not progress noise.
                if 'id' in value:
                    self.messages.put_nowait(value)
        except Exception:
            with contextlib.suppress(queue.Full):
                self.messages.put_nowait(None)

    def _send(self, message):
        try:
            self.process.stdin.write(json.dumps(message, ensure_ascii=True) + '\n')
            self.process.stdin.flush()
        except (OSError, ValueError, AttributeError) as error:
            raise SetupError('CODEX_CONNECTION', 'The Codex helper stopped responding.',
                             'Choose Check again. Setup will inspect the saved permission state before another change.') from error

    def call(self, method, params):
        self.serial += 1
        request_id = self.serial
        self._send({'id':request_id, 'method':method, 'params':params})
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if self.cancel.is_set():
                raise Cancelled()
            try:
                value = self.messages.get(timeout=min(.2, max(.01, deadline-time.monotonic())))
            except queue.Empty:
                continue
            if value is None:
                raise SetupError('CODEX_CONNECTION', 'The Codex helper closed its connection.', 'Choose Check again.')
            if 'method' in value:
                # This integration never answers an authentication, command,
                # elicitation or other human approval request on the user's behalf.
                self._send({'id':value['id'], 'error':{'code':-32601,'message':'This setup client supports local hook configuration only.'}})
                continue
            if value.get('id') != request_id:
                continue
            if 'error' in value:
                error = value['error']
                code = 'CODEX_HELPER_OLD' if error.get('code') == -32601 else 'CODEX_SETTINGS_CHANGED'
                raise SetupError(code, 'Codex could not complete this settings check.',
                    'Choose Check again. If the helper is incompatible, setup can get its supported private copy.')
            if 'result' not in value:
                raise SetupError('CODEX_RESPONSE', 'Codex returned an incomplete settings response.', 'Choose Check again.')
            return value['result']
        raise SetupError('CODEX_TIMEOUT', 'The Codex settings check took too long.',
                         'Choose Check again. A permission save may have completed; setup will inspect it before retrying.')

    def __exit__(self, *args):
        process = self.process
        if not process:
            return
        with contextlib.suppress(OSError):
            process.stdin.close()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=2)
        if process.stdout:
            process.stdout.close()


def codex_home(loc):
    configured = os.environ.get('CODEX_HOME')
    expected = (loc.home / '.codex').resolve()
    if configured and loc.home.resolve() == Path.home().resolve() and Path(configured).resolve() != expected:
        raise SetupError('CODEX_HOME_DIFFERENT', 'Codex uses a different settings folder on this computer.',
                         'Keep that folder unchanged. The setup-managed hooks must be installed in the same Codex profile before they can be approved.')
    return expected


def _store_roots(app_id):
    """Resolve the detected current-user Store package, without elevation."""
    family, separator, _ = app_id.partition('!')
    if not separator or not re.fullmatch(r'[A-Za-z0-9._-]{1,200}', family):
        return []
    script = ('Get-AppxPackage | Where-Object { $_.PackageFamilyName -eq $env:PM_SETUP_PACKAGE_FAMILY } | '
              'Select-Object -ExpandProperty InstallLocation | ConvertTo-Json -Compress')
    try:
        result = run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],
                     env=dict(os.environ,PM_SETUP_PACKAGE_FAMILY=family),timeout=8)
        if result.returncode or not result.stdout.strip():
            return []
        paths = json.loads(result.stdout)
        paths = [paths] if isinstance(paths,str) else paths
        return [Path(p) for p in paths if isinstance(p,str) and Path(p).is_absolute()]
    except (SetupError,ValueError,TypeError):
        return []


def cli_candidates(loc, host=None, *, which=shutil.which):
    """Desktop helper first, then existing installations, then our private copy."""
    candidates = []
    if host and host.location:
        app = Path(host.location)
        if loc.system == 'Darwin' and app.suffix == '.app':
            for rel in ('Contents/Resources/codex-cli/bin/codex', 'Contents/Resources/codex',
                        'Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'):
                candidates.append((app/rel, 'desktop'))
        elif loc.system == 'Windows':
            for parent in (app.parent, app.parent/'app'):
                for rel in ('resources/codex-cli/bin/codex.exe', 'resources/codex.exe',
                            'resources/codex-cli/codex.exe'):
                    candidates.append((parent/rel, 'desktop'))
    if loc.system == 'Windows' and host and host.app_id and not host.location:
        for root in _store_roots(host.app_id):
            for parent in (root,root/'app'):
                for rel in ('resources/codex-cli/bin/codex.exe','resources/codex.exe','resources/codex-cli/codex.exe'):
                    candidates.append((parent/rel,'desktop'))
    found = which('codex')
    if not found and loc.system == 'Linux':
        from .system import linux_command
        found = linux_command(loc.home, 'codex')   # installed for this account, not on Setup's PATH
    if found:
        shim = Path(found)
        candidates.append((shim, 'existing'))
        if loc.system == 'Linux':
            # npm's codex command is a Node script: the native program behind it runs without Node on Setup's PATH.
            try:
                package = shim.resolve().parent.parent
                for binary in sorted(package.glob('vendor/*/codex/codex')) + sorted(
                        package.parent.glob('codex*/vendor/*/codex/codex')):
                    candidates.append((binary, 'existing'))
            except (OSError, RuntimeError):
                pass
        if loc.system == 'Windows' and shim.suffix.lower() in ('.cmd', '.bat', '.ps1'):
            # Reuse the native binary behind npm's command shim without a shell
            # or a Node.js install. These are bounded package-owned locations.
            for binary in sorted(shim.parent.glob('node_modules/@openai/codex*/vendor/*/codex/codex.exe')):
                candidates.append((binary, 'existing'))
    if loc.system == 'Darwin':
        for p in (loc.home/'.local/bin/codex', Path('/opt/homebrew/bin/codex'), Path('/usr/local/bin/codex')):
            candidates.append((p, 'existing'))
    elif loc.system == 'Linux':
        for p in (loc.home/'.local/bin/codex', loc.home/'.cargo/bin/codex', Path('/usr/local/bin/codex'),
                  Path('/usr/bin/codex')):
            candidates.append((p, 'existing'))
    else:
        for p in (loc.home/'AppData/Local/Programs/OpenAI/Codex/bin/codex.exe',
                  loc.home/'.local/bin/codex.exe', loc.home/'scoop/shims/codex.exe'):
            candidates.append((p, 'existing'))
    base = loc.data/'support/codex'
    for marker in sorted(base.glob('*/installed.json'), reverse=True):
        try:
            saved = read_json(marker)
            p = marker.parent/saved['binary']
            if plain(p).is_file() and digest(p) == saved['sha256']:
                candidates.append((p, 'setup'))
        except (OSError, KeyError, SetupError, TypeError):
            continue
    seen = set()
    for candidate, source in candidates:
        try:
            path = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if str(path) in seen or not path.is_file() or path.suffix.lower() in ('.cmd', '.bat', '.ps1'):
            continue
        seen.add(str(path))
        yield path, source


def inspect_cli(path, source):
    result = run([path, '--version'], timeout=8)
    version = (result.stdout or result.stderr).strip()
    if result.returncode or not re.fullmatch(r'codex-cli [A-Za-z0-9.+_-]+', version):
        raise SetupError('CODEX_HELPER_OLD', 'This Codex helper could not identify its version.')
    return {'path':str(path), 'source':source, 'version':version.removeprefix('codex-cli '), 'sha256':digest(path)}


def install_private_cli(loc, emit, cancel):
    arch = platform.machine().lower()
    if loc.system == 'Darwin':
        key = 'mac-arm64' if arch in ('arm64','aarch64') else 'mac-x64'
    elif loc.system == 'Linux':
        key = 'linux-arm64' if arch in ('arm64','aarch64') else 'linux-x64'
    else:
        key = 'windows-x64'
    item = read_json(loc.bundle/'release.json').get('codex_cli', {}).get(key)
    if not item:
        raise SetupError('CODEX_PACKAGE_MISSING', 'This installer has no verified Codex helper for this computer.')
    target = plain(loc.data/'support/codex'/(item['version']+'-'+key))
    marker = target/'installed.json'
    if target.exists():
        saved = read_json(marker)
        binary = target/item['binary']
        if saved.get('archive_sha256') == item['sha256'] and binary.is_file() and digest(binary) == saved.get('sha256'):
            return inspect_cli(binary, 'setup')
        raise SetupError('CODEX_HELPER_CHANGED', 'The private Codex helper needs repair.',
                         'Save diagnostics. Setup preserves this folder rather than replacing changed files.')
    emit('codex', 'Downloading the Codex component used to review permissions', None)
    archive = download(item['url'], loc.data/'downloads'/item['file'], item['sha256'], emit, cancel)
    stage = loc.data/'staging'/('codex-'+str(uuid.uuid4()))
    extract_archive(archive, stage, max_bytes=1024**3)
    try:
        binary = plain(stage/item['binary'])
        if not binary.is_file():
            raise SetupError('CODEX_PACKAGE_FORMAT', 'The downloaded Codex helper has an unexpected layout.')
        if loc.system in ('Darwin', 'Linux'):
            binary.chmod(0o700)
        inspected = inspect_cli(binary, 'setup')
        write_json(stage/'installed.json', {'binary':item['binary'], 'sha256':inspected['sha256'],
                                           'archive_sha256':item['sha256'], 'version':item['version']})
        if cancel.is_set():
            raise Cancelled()
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_with_retry(stage, target, seconds=120)
        return {**inspected, 'path':str(target/item['binary'])}
    finally:
        if stage.exists():
            shutil.rmtree(stage)
