# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""OpenClaw's own command, as Setup uses it (7.7.0). Setup never edits OpenClaw's JSON5 settings file by hand.

Checked with OpenClaw 2026.11.1:
- `openclaw --version` prints "OpenClaw 2026.11.1 (<commit>)".
- `openclaw config set <path> <json> --strict-json` works whether or not a Gateway runs (a running one applies it at
  once) and can be made conditional: `--expect-current-absent`, or `--expect-current-json <json>` for exactly the
  value Setup wrote; anything else is refused and nothing is saved. `openclaw config get <path> --json` exits 1 when
  the path is unset; `openclaw config unset <path>` exits 1 when it is absent; `openclaw config file` prints the
  settings file OpenClaw really uses.
- `openclaw mcp set` and `mcp unset` refuse while a Gateway owns OpenClaw's state ("exclusive offline state
  ownership"); `mcp show <name> --json` and `mcp list --json` work either way. So the memory connection is written
  with `config set mcp.servers.<name>`.
- `openclaw plugins inspect <id> --json` exits 1 with "Plugin not found" when there is none; `plugins install -l
  <folder> --force` links a local folder (a running Gateway applies it at once); `plugins uninstall <id> --force`
  removes the plugin's settings, install record and load path and keeps the linked folder.
Every call has a time limit, no input and (on Windows) no window. On Windows npm installs OpenClaw as openclaw.cmd,
which hands its arguments to cmd.exe: there Setup starts the Node script that file names with Node directly
(start_words), so a JSON value's quotes and brackets, or a & or % in a folder name, reach OpenClaw unchanged.
Standard library only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from .system import SetupError

TIMEOUT = 60                       # a plugin install is applied through a running Gateway
VERSION_RE = re.compile(r'\bOpenClaw\s+v?(\d{4})\.(\d{1,2})\.(\d{1,3})\b')
ABSENT_CONFIG = ('unset', 'not found')
ABSENT_PLUGIN = 'plugin not found'
GATEWAY_OWNS = ('state ownership', 'stop the gateway')
# The script an npm command file starts: "%dp0%\node_modules\...\x.mjs" (npm 7 and later) or "%~dp0\..." (older npm).
SHIM_TARGET = re.compile(r'"%~?dp0%?\\+([^"%]+?\.[cm]?js)"', re.I)


def command(loc):
    from .search_connector import openclaw_command
    return openclaw_command(loc)


def start_words(program, *, windows=None):
    """The words that start `program`. On Windows an npm command file (.cmd) is read and the Node script it names is
    started with Node directly, as the file itself would (the node.exe beside it first, else Node on PATH), so no
    argument passes through cmd.exe. Anything else, or a file that is not npm's, is started as it is."""
    windows = os.name == 'nt' if windows is None else windows
    path = Path(program)
    if not windows or path.suffix.lower() != '.cmd':
        return [program]
    try:
        found = SHIM_TARGET.findall(path.read_text(encoding='utf-8', errors='replace'))
    except OSError:
        return [program]
    if not found:
        return [program]
    script = path.parent.joinpath(*[part for part in re.split(r'[\\/]+', found[-1]) if part not in ('', '.')])
    node = path.parent / 'node.exe'
    if not node.is_file():
        on_path = shutil.which('node.exe')
        node = Path(on_path) if on_path else None
    if node is None or not script.is_file():
        return [program]
    return [str(node), str(script)]


def run(loc, *args, timeout=TIMEOUT, program=None):
    """One OpenClaw command: the finished process, or SetupError when it cannot be started or does not answer."""
    program = program or command(loc)
    if not program:
        raise SetupError('OPENCLAW_NOT_FOUND', 'OpenClaw’s command was not found on this computer.', 'Nothing was changed.')
    try:
        return subprocess.run([*start_words(program), *[str(a) for a in args]], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, encoding='utf-8', errors='replace',
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0)
    except subprocess.TimeoutExpired as error:
        raise SetupError('OPENCLAW_TIMEOUT', 'OpenClaw did not answer in time.', 'Nothing more was changed. Try again later.') from error
    except OSError as error:
        raise SetupError('OPENCLAW_START_FAILED', 'OpenClaw’s command could not be started.', 'Nothing was changed.') from error


def said(done):
    return ((done.stdout or '') + '\n' + (done.stderr or '')).lower()


def version(loc, *, timeout=15):
    """(year, month, release) of the OpenClaw found, or None."""
    try:
        done = run(loc, '--version', timeout=timeout)
    except SetupError:
        return None
    match = VERSION_RE.search((done.stdout or '') + ' ' + (done.stderr or ''))
    return tuple(int(part) for part in match.groups()) if done.returncode == 0 and match else None


def text_version(value):
    return '.'.join(str(part) for part in value) if value else ''


def _json(done):
    try:
        value = json.loads(done.stdout or '')
    except ValueError:
        return None
    return value


def config_file(loc):
    """The settings file OpenClaw really uses, or None."""
    done = run(loc, 'config', 'file', timeout=20)
    path = (done.stdout or '').strip().splitlines()[-1:] if done.returncode == 0 else []
    if path and Path(path[0]).is_absolute():
        return Path(path[0])
    return None


def config_get(loc, path):
    """(True, value) when set, (False, None) when unset. SetupError when OpenClaw cannot say."""
    done = run(loc, 'config', 'get', path, '--json', timeout=20)
    if done.returncode == 0:
        value = _json(done)
        if value is None and (done.stdout or '').strip() not in ('null',):
            raise SetupError('OPENCLAW_UNREADABLE', 'OpenClaw’s answer could not be read.', 'Nothing was changed.')
        return True, value
    if any(word in said(done) for word in ABSENT_CONFIG):
        return False, None
    raise SetupError('OPENCLAW_UNREADABLE', 'OpenClaw could not read its settings.', 'Nothing was changed.')


def config_set(loc, path, value, *, expect_absent=False, expect=None):
    """Set one value, only when the current one is what Setup expects (absent, or exactly `expect`)."""
    args = ['config', 'set', path, json.dumps(value, separators=(',', ':')), '--strict-json']
    if expect_absent:
        args.append('--expect-current-absent')
    elif expect is not None:
        args += ['--expect-current-json', json.dumps(expect, separators=(',', ':'))]
    done = run(loc, *args, timeout=30)
    return done.returncode == 0


def config_unset(loc, path):
    done = run(loc, 'config', 'unset', path, timeout=30)
    return done.returncode == 0 or any(word in said(done) for word in ABSENT_CONFIG)


def mcp_show(loc, name):
    """(True, entry) or (False, None) for OpenClaw's memory connection entry `name`."""
    done = run(loc, 'mcp', 'show', name, '--json', timeout=20)
    if done.returncode == 0:
        value = _json(done)
        if not isinstance(value, dict):
            raise SetupError('OPENCLAW_UNREADABLE', 'OpenClaw’s answer could not be read.', 'Nothing was changed.')
        return True, value
    if 'no mcp server named' in said(done):
        return False, None
    raise SetupError('OPENCLAW_UNREADABLE', 'OpenClaw could not read its connections.', 'Nothing was changed.')


def plugin_inspect(loc, plugin_id):
    """OpenClaw's record of the plugin `plugin_id` ({'rootDir', 'source', ...}) or None when there is none."""
    done = run(loc, 'plugins', 'inspect', plugin_id, '--json', timeout=30)
    if done.returncode == 0:
        value = _json(done)
        plugin = value.get('plugin') if isinstance(value, dict) else None
        if not isinstance(plugin, dict):
            raise SetupError('OPENCLAW_UNREADABLE', 'OpenClaw’s answer could not be read.', 'Nothing was changed.')
        return plugin
    if ABSENT_PLUGIN in said(done):
        return None
    raise SetupError('OPENCLAW_UNREADABLE', 'OpenClaw could not list its plugins.', 'Nothing was changed.')


def gateway_owns(done):
    """True when OpenClaw refused a change because its Gateway runs (OpenClaw 2026.11.1's `mcp set`/`mcp unset`)."""
    return done.returncode != 0 and any(word in said(done) for word in GATEWAY_OWNS)
