# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.7.0: OpenClaw in full. Setup installs and removes two things in OpenClaw, with OpenClaw's own command only
(pmsetup/openclaw_cli.py), after a backup of the settings file OpenClaw uses, and only ever its own entries:

- the plugin "project-memory" (the release's openclaw-plugin folder, copied to Setup's data folder and linked with
  `openclaw plugins install -l`), with the two plugin settings it needs: conversation access for its hooks (OpenClaw
  blocks a non-bundled plugin's message hooks without it) and the data folder it reads its launcher from;
- the memory connection "project-memory" (`mcp.servers`): the host-side connector in its OpenClaw mode, for the
  projects set up for OpenClaw.

The plugin starts the installed release's hook dispatcher through <data>/bin/project-memory-openclaw.json, which
every Install / update rewrites, so an update needs no change in OpenClaw. On a Mac the connection starts
<data>/bin/project-memory-openclaw.sh for the same reason; on Windows it names the release's Python and Install /
update sets it again. A plugin or connection of that name Setup did not install is left alone and named; a refusal
is a line with the command to run, never a failed run. Nothing here changes OpenClaw's agents or workspaces: OpenClaw
saves to a project when an agent's workspace is that project's folder.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shlex
import shutil
import time

from . import VERSION
from . import openclaw_cli as cli
from .system import Host, SetupError, atomic_write, digest, plain, read_json, write_json

NAME = 'project-memory'                       # the plugin's id and the memory connection's name in OpenClaw
STATE_KEY = 'openclaw'                        # Setup's record in installation.json
PLUGIN_DIR = 'openclaw-plugin'                # in the release's app folder, and the copy in Setup's data folder
PLUGIN_FILES = ('package.json', 'openclaw.plugin.json', 'index.js')
LAUNCHER = 'bin/project-memory-openclaw.json'
CONNECTOR = 'bin/project-memory-openclaw.sh'
BACKUPS = 'backups/openclaw'
KEEP_BACKUPS = 5
TESTED = (2026, 11, 1)                        # the OpenClaw this release was tested with, and the oldest it supports
MINIMUM = TESTED
EVENTS = ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'PostCompact')
ACCESS_KEY = 'plugins.entries.' + NAME + '.hooks.allowConversationAccess'
DATA_KEY = 'plugins.entries.' + NAME + '.config.dataFolder'
CONNECTION_KEY = 'mcp.servers.' + NAME
CHECKBOX = 'Let OpenClaw save without asking (recommended)'
OPTION_NOTE = ('OpenClaw saves progress and task records in the selected projects without a prompt. Decisions still need '
               'your OK. Setup adds a small Project Memory plugin to OpenClaw and lets it read each message to record '
               'that it arrived (OpenClaw calls this conversation access); no message text leaves OpenClaw. You can '
               'turn saving off per project with the OpenClaw saving… button.')
WORKSPACE_NOTE = 'OpenClaw saves to a project when an agent’s workspace is that project’s folder.'


# ------------------------------------------------------------------------------------------- what Setup writes
def release_plugin(loc):
    return loc.release / 'app' / PLUGIN_DIR


def plugin_folder(loc):
    return loc.data / PLUGIN_DIR


def launcher_body(loc):
    """What the plugin reads on every call: the installed release's Python and hook dispatcher."""
    return (json.dumps({'format': 1, 'python': str(loc.interpreter), 'hook': str(loc.release / 'app/hook.py'),
                        'release': VERSION}, indent=2) + '\n').encode()


# The connector's folder goes on the path first: the private Python starts it isolated (-I), as Cowork's plugin does.
BOOTSTRAP = ('import sys;sys.path.insert(0,sys.argv[1]);'
             'from project_memory_cowork_server import main;raise SystemExit(main(sys.argv[2:]))')


def connector_folder(loc):
    return loc.release / 'app/cowork-server'


def connector_args(loc, release=None):
    folder = Path(release) / 'app/cowork-server' if release is not None else connector_folder(loc)
    return ['-I', '-B', '-c', BOOTSTRAP, str(folder), '--registry-file', str(loc.state_file), '--host', 'openclaw']


def connector_script(loc, release=None, version=VERSION):
    """macOS: the memory connection's launcher, rewritten by every Install / update and by going back (it names the
    release: the installed one, or `release`)."""
    python = Path(release) / 'python/bin/python3' if release is not None else loc.interpreter
    return ('#!/bin/sh\n'
            f'# Project Memory Setup {version}: OpenClaw\'s memory connection (projects set up for OpenClaw).\n'
            '# Install / update rewrites this file, so OpenClaw keeps starting the installed release.\n'
            'exec ' + ' '.join(shlex.quote(str(word)) for word in [python] + connector_args(loc, release)) + ' "$@"\n').encode()


def connection(loc):
    """OpenClaw's mcp.servers entry for Project Memory."""
    # No "env": OpenClaw shows every env value as redacted (mcp show, config get), so an entry with one could never be
    # compared with what Setup wrote. The connector sets what it needs itself.
    if loc.system == 'Darwin':
        return {'command': str(loc.data / CONNECTOR), 'args': []}
    return {'command': str(loc.interpreter), 'args': connector_args(loc)}


def ours(loc, entry):
    """Whether an mcp.servers entry is Setup's: it names Setup's launcher, or the connector in its OpenClaw mode."""
    if not isinstance(entry, dict):
        return False
    words = [str(entry.get('command') or '')] + [str(a) for a in entry.get('args') or [] if isinstance(a, (str, int))]
    return (str(loc.data / CONNECTOR) in words or
            (any(Path(w).name == 'cowork-server' for w in words) and 'openclaw' in words))


def _record(state):
    value = state.get(STATE_KEY) if isinstance(state, dict) else None
    return value if isinstance(value, dict) else None


def has_record(state):
    return _record(state) is not None


# ------------------------------------------------------------------------------------------- finding OpenClaw
def found(loc, *, probe_version=True):
    """{'command', 'version', 'supported', 'newer_than_tested'} for the OpenClaw on this computer (command None: none)."""
    program = cli.command(loc)
    value = cli.version(loc) if program and probe_version else None
    return {'command': program, 'version': cli.text_version(value),
            'supported': bool(value and value >= MINIMUM), 'newer_than_tested': bool(value and value > TESTED)}


def host(loc, *, probe_version=True):
    """The first page's OpenClaw entry (system.Host)."""
    info = found(loc, probe_version=probe_version)
    if not info['command']:
        return Host('openclaw', 'OpenClaw', False, '', 'Not found. You can locate the application.', '')
    if probe_version and not info['supported']:
        return Host('openclaw', 'OpenClaw', False, info['command'],
                    'OpenClaw ' + (info['version'] or 'of an unknown version') + ' found. Project Memory needs OpenClaw '
                    + cli.text_version(MINIMUM) + ' or newer; update OpenClaw, then check again.', info['version'])
    return Host('openclaw', 'OpenClaw', True, info['command'], 'Detected on this computer', info['version'])


def nix_mode():
    return os.environ.get('OPENCLAW_NIX_MODE', '').strip() == '1'


# ------------------------------------------------------------------------------------------- files in Setup's data folder
def _put(path, body, *, executable=False):
    path = plain(path)
    atomic_write(path, body)
    if executable and os.name != 'nt':
        os.chmod(path, 0o755)
    return {'path': str(path), 'sha256': digest(path)}


def _same(item):
    try:
        path = plain(Path(item['path']))
        return path.is_file() and digest(path) == item['sha256']
    except (OSError, SetupError, KeyError, TypeError):
        return False


def put_files(loc):
    """The plugin's files and the launchers, from the installed release. {relative name: {'path', 'sha256'}}."""
    source = release_plugin(loc)
    files = {}
    for name in PLUGIN_FILES:
        body = (source / name).read_bytes()
        files[PLUGIN_DIR + '/' + name] = _put(plugin_folder(loc) / name, body)
    files[LAUNCHER] = _put(loc.data / LAUNCHER, launcher_body(loc))
    if loc.system == 'Darwin':
        files[CONNECTOR] = _put(loc.data / CONNECTOR, connector_script(loc), executable=True)
    return files


def files_current(loc, record):
    """The recorded files are Setup's own, unchanged, and those this release would write now."""
    files = (record or {}).get('files')
    if not isinstance(files, dict):
        return False
    try:
        expected = {PLUGIN_DIR + '/' + name: (release_plugin(loc) / name).read_bytes() for name in PLUGIN_FILES}
    except OSError:
        return False
    expected[LAUNCHER] = launcher_body(loc)
    if loc.system == 'Darwin':
        expected[CONNECTOR] = connector_script(loc)
    import hashlib
    return (set(files) == set(expected) and all(_same(files[k]) for k in files) and
            all(files[k]['sha256'] == hashlib.sha256(body).hexdigest() for k, body in expected.items()))


def drop_files(record):
    """Remove Setup's own files (unchanged since it wrote them) and the plugin folder when it is empty."""
    for item in ((record or {}).get('files') or {}).values():
        if _same(item):
            try:
                Path(item['path']).unlink()
            except OSError:
                pass
    folders = {Path(item['path']).parent for item in ((record or {}).get('files') or {}).values()
               if isinstance(item, dict) and isinstance(item.get('path'), str) and Path(item['path']).parent.name == PLUGIN_DIR}
    for folder in folders:
        try:
            folder.rmdir()
        except OSError:
            pass


def backup(loc, record):
    """A copy of OpenClaw's settings file before Setup's first change of this run (the newest five are kept)."""
    if record.get('backup_run') == record.get('run'):
        return
    source = cli.config_file(loc)
    if source is None or not source.is_file():
        record['backup'] = None
        record['backup_run'] = record.get('run')
        return
    folder = plain(loc.data / BACKUPS)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ('openclaw-' + time.strftime('%Y%m%d-%H%M%S') + '-' + str(int(time.time() * 1000) % 1000) + source.suffix)
    shutil.copy2(source, target)
    if os.name != 'nt':
        os.chmod(target, 0o600)
    record['backup'] = {'from': str(source), 'path': str(target), 'sha256': digest(target)}
    record['backup_run'] = record.get('run')
    kept = sorted((p for p in folder.glob('openclaw-*') if p.is_file()), key=lambda p: p.stat().st_mtime)
    for old in kept[:-KEEP_BACKUPS]:
        try:
            old.unlink()
        except OSError:
            pass


# ------------------------------------------------------------------------------------------- in OpenClaw
def _command_line(*args):
    return 'openclaw ' + ' '.join(shlex.quote(str(a)) for a in args)


def _put_plugin(loc, record, notes):
    existing = cli.plugin_inspect(loc, NAME)
    folder = str(plain(plugin_folder(loc)))
    root = existing.get('rootDir') if isinstance(existing, dict) else None
    if existing is not None and (not isinstance(root, str) or os.path.normcase(os.path.abspath(root)) != os.path.normcase(folder)):
        notes.append(f'OpenClaw already has a plugin named "{NAME}" that Setup did not install, so Setup left it alone. '
                     'Remove it in OpenClaw first if you want Setup to add its own: ' + _command_line('plugins', 'uninstall', NAME))
        return False
    if existing is None:
        backup(loc, record)
        done = cli.run(loc, 'plugins', 'install', '-l', folder, '--force')
        if done.returncode != 0:
            notes.append('OpenClaw did not accept the Project Memory plugin. To add it yourself: ' +
                         _command_line('plugins', 'install', '-l', folder, '--force'))
            return False
        record['plugin'] = {'id': NAME, 'folder': folder, 'installed_at_ms': int(time.time() * 1000)}
    else:
        record.setdefault('plugin', {'id': NAME, 'folder': folder, 'installed_at_ms': int(time.time() * 1000)})
        # New code in the linked folder: a running Gateway loads it now (without one it loads at the next start).
        cli.run(loc, 'plugins', 'reload', NAME, timeout=30)
    return True


def _put_key(loc, record, path, value, notes):
    """Setup's own value for one plugin setting: added when absent, kept up to date when it is still Setup's."""
    keys = record.setdefault('keys', {})
    present, current = cli.config_get(loc, path)
    if present and current == value:
        keys.setdefault(path, value)
        return True
    if present and (path not in keys or current != keys[path]):
        notes.append(f'OpenClaw’s setting {path} is set to something else, so Setup left it as it is.')
        return False
    backup(loc, record)
    if not cli.config_set(loc, path, value, expect_absent=not present, expect=current if present else None):
        notes.append(f'OpenClaw did not accept the setting {path}. To set it yourself: ' +
                     _command_line('config', 'set', path, json.dumps(value), '--strict-json'))
        return False
    keys[path] = value
    return True


def _put_connection(loc, record, notes):
    want = connection(loc)
    present, current = cli.mcp_show(loc, NAME)
    previous = (record.get('connection') or {}).get('installed')
    if present and current == want:
        record['connection'] = {'installed': copy.deepcopy(want)}
        return True
    if present and not (current == previous or ours(loc, current)):
        notes.append(f'OpenClaw already has a memory connection named "{NAME}" that Setup did not add, so Setup left it '
                     'alone. Remove it in OpenClaw first if you want Setup to add its own: ' +
                     _command_line('config', 'unset', CONNECTION_KEY))
        return False
    backup(loc, record)
    if not cli.config_set(loc, CONNECTION_KEY, want, expect_absent=not present, expect=current if present else None):
        notes.append('OpenClaw did not accept the memory connection. To add it yourself: ' +
                     _command_line('config', 'set', CONNECTION_KEY, json.dumps(want), '--strict-json'))
        return False
    record['connection'] = {'installed': copy.deepcopy(want)}
    return True


def install(loc, state):
    """Install / update for OpenClaw (Setup's lock is held by the caller; `state` is saved by the caller).

    Returns the integration record: {'status', 'hooks', 'next', 'notes', ...}. Never raises for a refusal."""
    info = found(loc)
    if not info['command']:
        return {'status': 'needs_attention', 'hooks': 'unverified', 'notes': [],
                'next': 'OpenClaw was not found on this computer. Install OpenClaw, then run Install / update again.'}
    if not info['supported']:
        return {'status': 'needs_attention', 'hooks': 'unverified', 'notes': [], 'version': info['version'],
                'next': 'Project Memory needs OpenClaw ' + cli.text_version(MINIMUM) + ' or newer (found ' +
                        (info['version'] or 'an unknown version') + '). Update OpenClaw, then run Install / update again.'}
    if nix_mode():
        return {'status': 'needs_attention', 'hooks': 'unverified', 'notes': [], 'version': info['version'],
                'next': 'OpenClaw’s settings are managed by Nix here (OPENCLAW_NIX_MODE), so Setup changed nothing. '
                        'Add the Project Memory plugin and connection in your Nix configuration.'}
    try:
        files = put_files(loc)
    except OSError:
        return {'status': 'needs_attention', 'hooks': 'unverified', 'notes': [], 'version': info['version'],
                'next': 'This release’s OpenClaw plugin files are missing, so Setup changed nothing in OpenClaw. Run '
                        'Install / update again; if it stays, send the Diagnostics report.'}
    record = state.setdefault(STATE_KEY, {})
    record['run'] = int(time.time() * 1000)
    record['files'] = files
    notes = []
    plugin = _put_plugin(loc, record, notes)
    if plugin:
        _put_key(loc, record, ACCESS_KEY, True, notes)
        _put_key(loc, record, DATA_KEY, str(loc.data), notes)
    connected = _put_connection(loc, record, notes)
    replaced = _replace_search_entry(loc, state) if connected else False
    record.update(version=info['version'], notes=list(notes), at_ms=int(time.time() * 1000))
    ready = plugin and connected and not notes
    next_step = ('Start a new chat with an OpenClaw agent whose workspace is a project set up for OpenClaw. ' +
                 WORKSPACE_NOTE)
    if replaced:
        next_step += (' The read-only search connection Setup had added to OpenClaw was taken out: the full '
                      'connection includes search.')
    if info['newer_than_tested']:
        # Said, never a reason to stop: OpenClaw's plugin interface is marked experimental and may change.
        notes.append('This OpenClaw (' + info['version'] + ') is newer than the one Project Memory was tested with (' +
                     cli.text_version(TESTED) + '). If capture stops after an OpenClaw update, run Check setup again.')
    return {'status': 'installed' if ready else 'needs_attention', 'hooks': 'awaiting_host_verification',
            'version': info['version'], 'notes': notes, 'reused': False, 'next': next_step}


def _replace_search_entry(loc, state):
    """The full connection includes search, so Setup's own read-only search entry for OpenClaw goes (only Setup's
    own entry, the way the search connector removes it). True when one was taken out; a refusal keeps it."""
    from . import search_connector
    if 'openclaw' not in search_connector._records(state):
        return False
    try:
        warnings = search_connector.remove_locked(loc, state, apps=['openclaw'])
    except Exception:  # noqa: BLE001 - the old entry stays; it does no harm beside the full connection
        return False
    return not warnings


def current(loc, state):
    """Install / update may reuse the OpenClaw setup: Setup's files are this release's and nothing was refused."""
    record = _record(state)
    return bool(record and files_current(loc, record) and not record.get('notes') and record.get('plugin')
                and record.get('connection') and (state.get('integrations') or {}).get('openclaw', {}).get('status') == 'installed')


def refresh(loc, state):
    """After an update of other apps: the plugin's files and launchers name this release (OpenClaw is not asked)."""
    record = _record(state)
    if not record:
        return False
    try:
        record['files'] = put_files(loc)
        return True
    except (OSError, SetupError):
        return False


def repoint(loc, state, release, target):
    """Go back: a release with OpenClaw support gets the plugin and launchers from its own files; a release without it
    (before 7.7.0, whose Setup knows no OpenClaw) has Setup's plugin and connection taken out of OpenClaw, and OpenClaw
    leaves Setup's list. Returns a line for the report, or None."""
    record = _record(state)
    if not record:
        return None
    release = Path(release)
    plugin = release / 'app' / PLUGIN_DIR
    if all((plugin / name).is_file() for name in PLUGIN_FILES):
        try:
            files = {}
            for name in PLUGIN_FILES:
                files[PLUGIN_DIR + '/' + name] = _put(plugin_folder(loc) / name, (plugin / name).read_bytes())
            python = release / 'python' / ('python.exe' if loc.system == 'Windows' else 'bin/python3')
            files[LAUNCHER] = _put(loc.data / LAUNCHER, (json.dumps(
                {'format': 1, 'python': str(python), 'hook': str(release / 'app/hook.py'), 'release': target},
                indent=2) + '\n').encode())
            if loc.system == 'Darwin':
                # The memory connection's launcher starts the earlier release's connector too. (On Windows OpenClaw's
                # connection names a release's python.exe itself: Install / update in that Setup sets it again.)
                files[CONNECTOR] = _put(loc.data / CONNECTOR, connector_script(loc, release, target), executable=True)
            record['files'] = {**record.get('files', {}), **files}
            return None
        except (OSError, SetupError):
            return ('OpenClaw: Setup could not point its plugin at Project Memory ' + str(target) + '. Run Install / '
                    'update in that Setup with OpenClaw ticked.')
    lines = remove_locked(loc, state)
    for entry in (state.get('projects') or {}).values():
        if isinstance(entry, dict) and isinstance(entry.get('hosts'), list) and 'openclaw' in entry['hosts']:
            entry['hosts'] = [h for h in entry['hosts'] if h != 'openclaw']
            entry.pop('openclaw_grant', None)
    (state.get('integrations') or {}).pop('openclaw', None)
    return ('OpenClaw: Project Memory ' + str(target) + ' has no OpenClaw support, so Setup took its plugin and memory '
            'connection out of OpenClaw.' + (' ' + ' '.join(lines) if lines else ''))


def remove_locked(loc, state):
    """Take out only what Setup added. Returns plain lines for the report (each with the command to run itself)."""
    record = _record(state)
    if not record:
        return []
    lines = []
    if cli.command(loc):
        try:
            present, current = cli.mcp_show(loc, NAME)
            installed = (record.get('connection') or {}).get('installed')
            if present and (current == installed or ours(loc, current)):
                backup(loc, record)
                if not cli.config_unset(loc, CONNECTION_KEY):
                    lines.append('OpenClaw kept the Project Memory connection. To remove it yourself: ' +
                                 _command_line('config', 'unset', CONNECTION_KEY))
            elif present:
                lines.append(f'Kept the "{NAME}" memory connection in OpenClaw: it was changed since Setup added it.')
            for path, value in (record.get('keys') or {}).items():
                present, current = cli.config_get(loc, path)
                if present and current == value:
                    cli.config_unset(loc, path)
            plugin = cli.plugin_inspect(loc, NAME)
            root = plugin.get('rootDir') if isinstance(plugin, dict) else None
            if plugin is not None and isinstance(root, str) and \
                    os.path.normcase(os.path.abspath(root)) == os.path.normcase(str(plugin_folder(loc))):
                done = cli.run(loc, 'plugins', 'uninstall', NAME, '--force')
                if done.returncode != 0:
                    lines.append('OpenClaw kept the Project Memory plugin. To remove it yourself: ' +
                                 _command_line('plugins', 'uninstall', NAME, '--force'))
                present, current = cli.config_get(loc, 'plugins.entries.' + NAME)
                if present and current == {'enabled': False}:
                    cli.config_unset(loc, 'plugins.entries.' + NAME)   # the uninstall's own leftover
            elif plugin is not None:
                lines.append(f'Kept the "{NAME}" plugin in OpenClaw: Setup did not install it.')
        except SetupError as error:
            lines.append('OpenClaw could not be asked to remove Project Memory now (' + str(error) + '). To remove it '
                         'yourself: ' + _command_line('plugins', 'uninstall', NAME, '--force') + ' and ' +
                         _command_line('config', 'unset', CONNECTION_KEY))
    drop_files(record)
    state.pop(STATE_KEY, None)
    return lines


# ------------------------------------------------------------------------------------------- What's left
def status(loc, state):
    """What the OpenClaw row shows (no OpenClaw command is run)."""
    from .openclaw_grant import openclaw_projects
    record = _record(state)
    integration = (state.get('integrations') or {}).get('openclaw') or {}
    return {'recorded': record is not None, 'integration': integration.get('status'),
            'notes': list((record or {}).get('notes') or []), 'version': (record or {}).get('version'),
            'projects': openclaw_projects(state), 'files_current': bool(record and files_current(loc, record))}


def finish_status(st):
    """{'state', 'title', 'detail', 'buttons'} of the OpenClaw row."""
    projects = st['projects']
    allowed = [p['name'] for p in projects if p['allowed']]
    if not st['recorded']:
        return {'state': 'info', 'title': 'OpenClaw', 'buttons': [],
                'detail': 'Not set up. Tick OpenClaw on the first page to add Project Memory to it.'}
    if st['notes'] or st['integration'] != 'installed':
        return {'state': 'attention', 'title': 'OpenClaw needs attention', 'buttons': ['saving'],
                'detail': ' '.join(st['notes']) or 'Run Install / update again with OpenClaw ticked.'}
    if not projects:
        detail = 'The plugin and memory connection are in OpenClaw. No project is set up for OpenClaw yet.'
    else:
        detail = ('Saving without asking: ' + (', '.join(allowed) if allowed else 'no project') + '. ' + WORKSPACE_NOTE +
                  ' Start a new OpenClaw chat to load the plugin.')
    return {'state': 'done', 'title': 'OpenClaw saving', 'detail': detail, 'buttons': ['saving']}
