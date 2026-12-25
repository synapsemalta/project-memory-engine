# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: Project Memory search (read-only) in the person's other AI apps.

The connector (search-server/project_memory_search_server.py) lets an app with MCP search the memory of the
projects set up on this computer; it can never save. Setup adds it, when the person keeps the first page's
option ticked, to the apps it finds:

- OpenClaw, through its own command (`openclaw mcp set` / `openclaw mcp unset`): its settings file is JSON5,
  which Setup never edits by hand.
- Apps whose MCP settings are a plain JSON file with "mcpServers": Cursor (~/.cursor/mcp.json), GitHub Copilot
  CLI (~/.copilot/mcp-config.json), Gemini CLI (~/.gemini/settings.json) and Factory Droid (~/.factory/mcp.json).
  One entry, "project-memory-search": the file is read as strict JSON (anything else is left alone), a backup is
  kept before the first change, nothing else in it is touched, and an entry of that name Setup did not write is
  never replaced. Remove takes out only that entry (and an "mcpServers" or a file Setup itself created).

An app counts as found when its settings folder is in the person's home folder (OpenClaw: when its command is).
Any other app gets the same entry to copy. 7.2.1: an app searches only the projects the person
ticks for it (project_access.py; none until then, never a private project; 7.2.0 gave every app every project),
and the first page's option starts unticked. What an app reads goes to that app's AI, so the option says so.
Uninstall takes the entries out again.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time
import uuid

from . import VERSION
from . import project_access
from . import settings_fragments as fragments
from .project_links import project_name
from .system import SetupError, atomic_write, digest, plain, read_json, setup_lock, write_json

NAME = 'project-memory-search'
STATE_KEY = 'search_connector'
LAUNCHER = 'bin/project-memory-search.sh'
CHECKBOX = 'Let other AI apps search the projects you choose (read-only)'
# app: (name, settings folder, settings file, extra entry fields that app needs)
JSON_APPS = {
    'cursor': ('Cursor', '.cursor', '.cursor/mcp.json', {}),
    'copilot': ('GitHub Copilot CLI', '.copilot', '.copilot/mcp-config.json', {'type': 'local', 'tools': ['*']}),
    'gemini': ('Gemini CLI', '.gemini', '.gemini/settings.json', {}),
    'factory': ('Factory Droid', '.factory', '.factory/mcp.json', {'type': 'stdio'}),
}
ORDER = ('openclaw', 'cursor', 'copilot', 'gemini', 'factory')
NAMES = {'openclaw': 'OpenClaw', **{key: value[0] for key, value in JSON_APPS.items()}}
OPENCLAW_TIMEOUT = 20


# ------------------------------------------------------------------------------------------- what to start
def server_script(loc):
    return loc.release / 'app/search-server/project_memory_search_server.py'


def launcher_path(loc):
    return loc.data / LAUNCHER


def launcher_script(loc):
    """macOS: one small launcher in Setup's data folder, so the apps' entries survive updates (Install /
    update rewrites it to name the installed release), as the Cowork plugin's launcher does."""
    return ('#!/bin/sh\n'
            f'# Project Memory Setup {VERSION}: Project Memory search (read-only) for your other AI apps.\n'
            '# Install / update rewrites this file, so the apps that start it keep working.\n'
            'exec ' + shlex.quote(str(loc.interpreter)) + ' -I -B ' + shlex.quote(str(server_script(loc))) +
            ' --registry-file ' + shlex.quote(str(loc.state_file)) + ' "$@"\n').encode()


def launch(loc, app):
    """(command, args) an app starts the connector with. 7.4: Setup's own project list is named,
    never found through the HOME the app starts it with."""
    if loc.system == 'Darwin':
        return str(launcher_path(loc)), ['--app', app]
    # Windows: the release's own Python (rewritten by every Install / update), as the Cowork plugin does there.
    return str(loc.interpreter), ['-I', '-B', str(server_script(loc)), '--registry-file', str(loc.state_file), '--app', app]


def entry(loc, app):
    command, args = launch(loc, app)
    value = copy.deepcopy(JSON_APPS[app][3]) if app in JSON_APPS else {}
    value.update(command=command, args=args)
    return value


def snippet(loc):
    """The settings to copy into any other app (the common "mcpServers" JSON form)."""
    return json.dumps({'mcpServers': {NAME: entry(loc, 'other')}}, indent=2)


# ------------------------------------------------------------------------------------------- finding apps
def openclaw_command(loc):
    found = shutil.which('openclaw')
    if found:
        return found
    candidates = [loc.home / '.npm-global/bin/openclaw', loc.home / '.local/bin/openclaw', loc.home / '.openclaw/bin/openclaw',
                  Path('/opt/homebrew/bin/openclaw'), Path('/usr/local/bin/openclaw')]
    if loc.system == 'Windows':
        appdata = Path(os.environ.get('APPDATA', loc.home / 'AppData/Roaming'))
        candidates = [appdata / 'npm/openclaw.cmd', appdata / 'npm/openclaw.exe', loc.home / '.openclaw/bin/openclaw.exe']
    for candidate in candidates:
        try:
            if candidate.is_file() and (loc.system == 'Windows' or os.access(candidate, os.X_OK)):
                return str(candidate)
        except OSError:
            continue
    return None


def full_openclaw(state):
    """Whether OpenClaw has Project Memory's full connection (openclaw_setup's record under 'openclaw'): it includes
    search, so the read-only connector is neither offered to OpenClaw nor kept there."""
    return isinstance(state, dict) and isinstance(state.get('openclaw'), dict)


def found_apps(loc, state=None):
    """The apps on this computer Setup can add the connector to, in a fixed order."""
    if loc.system == 'Linux':
        # Linux: none yet. Where the other apps keep their settings there has not been tried, so no app is offered it.
        return []
    out = []
    for app in ORDER:
        try:
            if app == 'openclaw':
                if openclaw_command(loc) and not full_openclaw(state):
                    out.append(app)
            elif (loc.home / JSON_APPS[app][1]).is_dir():
                out.append(app)
        except OSError:
            continue
    return out


def _records(state):
    part = state.get(STATE_KEY) if isinstance(state, dict) else None
    apps = part.get('apps') if isinstance(part, dict) else None
    return apps if isinstance(apps, dict) else {}


def has_record(state):
    return bool(_records(state))


def offer_note(apps):
    names = [NAMES[a] for a in apps]
    listed = ', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else names[0]
    return (f'Adds a search connector to {listed}. Each app searches only the projects you choose for it on the results '
            'page (none until you do, never a private project), and can never save. What an app reads goes to its AI. '
            'Remove it any time on the results page.')


# ------------------------------------------------------------------------------------------- JSON settings
def _read(path):
    """(document, raw or None) of a strict-JSON settings file; SetupError for anything else."""
    return fragments.document(path)


def _servers(doc, path):
    servers = doc.get('mcpServers')
    if servers is not None and type(servers) is not dict:
        raise SetupError('SEARCH_CONNECTOR_FORMAT', f'{path.name}: its "mcpServers" is not an object.', 'Setup left the file as it is.')
    return servers or {}


def _indent(raw):
    """The indentation the file already uses (tabs or a number of spaces; 2 for a new file)."""
    if raw:
        try:
            for line in raw.decode('utf-8-sig').splitlines()[1:]:
                stripped = line.lstrip(' \t')
                if stripped and stripped != line:
                    lead = line[:len(line) - len(stripped)]
                    return '\t' if '\t' in lead else max(1, min(8, len(lead)))
        except UnicodeError:
            pass
    return 2


def _dump(value, raw):
    """The file's new bytes, in the form it had (7.2 review, finding 5): its indentation (or one line, when it was
    one line), a byte-order mark and a final line break are kept, so the only difference is Setup's entry."""
    text = None
    if raw:
        try:
            text = raw.decode('utf-8-sig').strip()
        except UnicodeError:
            text = None
    if text and '\n' not in text:
        body = json.dumps(value, ensure_ascii=False, separators=(', ', ': ') if '": ' in text else (',', ':'))
    else:
        body = json.dumps(value, indent=_indent(raw), ensure_ascii=False)
    if raw is None or raw.endswith(b'\n'):
        body += '\n'
    return (b'\xef\xbb\xbf' if raw and raw.startswith(b'\xef\xbb\xbf') else b'') + body.encode('utf-8')


def _write_app_file(path, value, raw):
    """Write an app's settings file, keeping its permissions."""
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        mode = None
    atomic_write(path, _dump(value, raw))
    if mode is not None and os.name != 'nt':
        os.chmod(path, mode)


def _backup_bytes(record):
    """The file as it was before Setup's entry, when its backup is still the one Setup kept; else None."""
    try:
        backup = plain(Path(record['backup']))
        if record.get('backup_sha256') and backup.is_file() and digest(backup) == record['backup_sha256']:
            return backup.read_bytes()
    except (OSError, SetupError, KeyError, TypeError):
        pass
    return None


def _parse_bytes(raw):
    try:
        value = json.loads(raw.decode('utf-8-sig'))
    except (ValueError, UnicodeError):
        return None
    return value if type(value) is dict else None


def _app_present(loc, app):
    """Whether the app is still on this computer (its settings folder; OpenClaw: its command)."""
    try:
        if app == 'openclaw':
            return openclaw_command(loc) is not None
        return (loc.home / JSON_APPS[app][1]).is_dir()
    except (OSError, KeyError):
        return False


def _install_json(loc, state, app):
    name, folder, relative, _ = JSON_APPS[app]
    if not (loc.home / folder).is_dir():
        # Never an app's own folder made by Setup (7.2 review, finding 2).
        raise SetupError('SEARCH_CONNECTOR_NO_APP', f'{name} is not on this computer (no {folder} folder), so Setup did not add it.',
                         'Nothing was changed.')
    path = plain(loc.home / relative)
    records = state.setdefault(STATE_KEY, {}).setdefault('apps', {})
    record = records.get(app)
    before = copy.deepcopy(record)
    want = entry(loc, app)
    doc, raw = _read(path)
    servers = _servers(doc, path)
    current = servers.get(NAME)
    ours = record is not None and current == record.get('installed')
    if current is not None and current != want and not ours:
        raise SetupError('SEARCH_CONNECTOR_TAKEN', f'{name} already has a different "{NAME}" entry, so Setup did not change it.',
                         'Remove that entry in ' + relative + ' first if you want Setup to add its own.')
    if current == want and record is not None:
        return {'changed': False}
    # A first entry here (or again, after the person took it out): what the file holds now is what removal restores.
    fresh = record is None or current is None
    backup = backup_sha = None
    if fresh and raw is not None:
        backup = loc.data / 'backups' / ('search-connector-' + app + '-' + str(uuid.uuid4()) + '.json')
        atomic_write(backup, raw)
        backup_sha = digest(backup)
    updated = copy.deepcopy(doc)
    if type(updated.get('mcpServers')) is not dict:
        updated['mcpServers'] = {}                 # absent, or null
    updated['mcpServers'][NAME] = copy.deepcopy(want)
    if fresh:
        record = {'kind': 'json', 'path': str(path), 'file_existed': raw is not None, 'had_servers': 'mcpServers' in doc,
                  'backup': str(backup) if backup else None, 'backup_sha256': backup_sha}
    record.update(installed=copy.deepcopy(want), previous=copy.deepcopy(current) if ours else None, pending=True,
                  at_ms=int(time.time() * 1000))
    records[app] = record
    write_json(loc.state_file, state)
    try:
        latest, _ = _read(path)                    # changed while Setup prepared it: leave it
        if latest != doc:
            raise SetupError('LOCAL_SETTINGS_CHANGES', f'{name}’s settings changed while Setup was preparing them.', 'Nothing was changed.')
        _write_app_file(path, updated, raw)
    except BaseException:
        # Nothing changed in the app, so Setup's record goes back to what it was (7.2 review, finding 4).
        if before is None:
            records.pop(app, None)
        else:
            records[app] = before
        write_json(loc.state_file, state)
        if backup is not None:
            try:
                backup.unlink()
            except OSError:
                pass
        raise
    record['pending'] = False
    write_json(loc.state_file, state)
    return {'changed': True}


def _remove_json(loc, state, app, record):
    """Take out only Setup's entry. Returns a warning, or None."""
    name = NAMES.get(app, app)
    path = Path(record['path'])
    try:
        path = plain(path)
        if not path.exists():
            return None
        doc, raw = _read(path)
        servers = _servers(doc, path)
    except (OSError, SetupError):
        return f'Kept {name}’s settings as they are: the file cannot be read safely now.'
    current = servers.get(NAME)
    if current is None:
        return None
    if current not in (record.get('installed'), record.get('previous')):
        return f'Kept the "{NAME}" entry in {name}: it was changed since Setup added it.'
    updated = copy.deepcopy(doc)
    del updated['mcpServers'][NAME]
    if not updated['mcpServers'] and not record.get('had_servers'):
        del updated['mcpServers']
    original = _backup_bytes(record)
    if original is not None and _parse_bytes(original) == updated:
        # Nothing else changed since: the file goes back exactly as it was, byte for byte (7.2 review, finding 5).
        mode = path.stat().st_mode & 0o777
        atomic_write(path, original)
        if os.name != 'nt':
            os.chmod(path, mode)
    elif not updated and not record.get('file_existed'):
        path.unlink()
    else:
        _write_app_file(path, updated, raw)
    return None


def _still_ours(loc, app, record):
    """True when the app is here and holds exactly Setup's entry; False when the app or the entry is gone or the
    entry was changed; None when that cannot be told now (it is left for the next run)."""
    if not _app_present(loc, app):
        return False
    try:
        if record.get('kind') == 'openclaw':
            return _openclaw_ours(loc, _openclaw_entry(loc))
        path = plain(Path(record['path']))
        doc, _ = _read(path)
        return _servers(doc, path).get(NAME) == record.get('installed')
    except (OSError, SetupError, KeyError, TypeError):
        return None


# ------------------------------------------------------------------------------------------- OpenClaw
def _openclaw(loc, *args, timeout=OPENCLAW_TIMEOUT):
    command = openclaw_command(loc)
    if not command:
        raise SetupError('OPENCLAW_NOT_FOUND', 'OpenClaw’s command was not found on this computer.', 'Nothing was changed.')
    from .openclaw_cli import start_words      # Windows: npm's openclaw.cmd is bypassed (no argument through cmd.exe)
    try:
        return subprocess.run([*start_words(command), 'mcp', *args], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0)
    except subprocess.TimeoutExpired as error:
        raise SetupError('OPENCLAW_TIMEOUT', 'OpenClaw did not answer in time.', 'Nothing was changed. Try again later.') from error
    except OSError as error:
        raise SetupError('OPENCLAW_START_FAILED', 'OpenClaw’s command could not be started.', 'Nothing was changed.') from error


def _openclaw_entry(loc):
    """What OpenClaw holds under NAME now: None when nothing, the text it shows otherwise."""
    shown = _openclaw(loc, 'show', NAME)
    if shown.returncode != 0:
        return None
    return (shown.stdout or '') + (shown.stderr or '')


def _openclaw_ours(loc, shown):
    """Whether what OpenClaw shows under NAME is Setup's: it names Setup's launcher or the connector."""
    return shown is not None and any(mark in shown for mark in (str(launcher_path(loc)), server_script(loc).name))


def _install_openclaw(loc, state):
    records = state.setdefault(STATE_KEY, {}).setdefault('apps', {})
    record = records.get('openclaw')
    want = entry(loc, 'openclaw')
    shown = _openclaw_entry(loc)
    # A server of this name that is not Setup's (it names neither Setup's launcher nor the connector) is left alone,
    # also when Setup had added one before and it was replaced since (7.2 review, finding 3).
    if shown is not None and not _openclaw_ours(loc, shown):
        if record is not None:
            del records['openclaw']
            write_json(loc.state_file, state)
        raise SetupError('SEARCH_CONNECTOR_TAKEN', f'OpenClaw already has a different "{NAME}" server, so Setup did not change it.',
                         f'Remove it with: openclaw mcp unset {NAME}')
    records['openclaw'] = {'kind': 'openclaw', 'installed': copy.deepcopy(want), 'pending': True, 'at_ms': int(time.time() * 1000)}
    write_json(loc.state_file, state)

    def put_back():
        if record is None:
            records.pop('openclaw', None)
        else:
            records['openclaw'] = record
        write_json(loc.state_file, state)
    try:
        done = _openclaw(loc, 'set', NAME, json.dumps(want, separators=(',', ':')))
        if done.returncode != 0:
            done = _openclaw_config_fallback(loc, done, want)
    except BaseException:
        put_back()
        raise
    if done.returncode != 0:
        put_back()
        raise SetupError('OPENCLAW_REFUSED', 'OpenClaw did not accept the search connector.', 'Nothing was changed in OpenClaw.')
    records['openclaw']['pending'] = False
    write_json(loc.state_file, state)
    return {'changed': True}


def _openclaw_config_fallback(loc, done, want=None):
    """7.7.0: OpenClaw 2026.11.1 refuses `mcp set` and `mcp unset` while its Gateway runs; its `config set` and
    `config unset` on mcp.servers.<name> are applied by the running Gateway instead (a set only when the entry is
    absent or still exactly what OpenClaw showed a moment ago). Returns a process-like result."""
    from types import SimpleNamespace
    from . import openclaw_cli
    if not openclaw_cli.gateway_owns(done):
        return done
    path = 'mcp.servers.' + NAME
    if want is None:
        ok = openclaw_cli.config_unset(loc, path)
    else:
        present, current = openclaw_cli.mcp_show(loc, NAME)
        ok = openclaw_cli.config_set(loc, path, want, expect_absent=not present, expect=current if present else None)
    return SimpleNamespace(returncode=0 if ok else 1, stdout='', stderr='')


def _remove_openclaw(loc, record):
    try:
        shown = _openclaw_entry(loc)
        if shown is None:
            return None
        if not _openclaw_ours(loc, shown):
            return f'Kept the "{NAME}" server in OpenClaw: it was changed since Setup added it.'
        done = _openclaw(loc, 'unset', NAME)
        if done.returncode != 0:
            done = _openclaw_config_fallback(loc, done)
    except SetupError:
        return f'OpenClaw could not be asked to remove the search connector now. To remove it yourself: openclaw mcp unset {NAME}'
    if done.returncode != 0:
        return f'OpenClaw kept the search connector. To remove it yourself: openclaw mcp unset {NAME}'
    return None


# ------------------------------------------------------------------------------------------- doing it
def _put_launcher(loc, state):
    if loc.system != 'Darwin':
        return
    path = plain(launcher_path(loc))
    body = launcher_script(loc)
    atomic_write(path, body)
    os.chmod(path, 0o755)
    state.setdefault(STATE_KEY, {})['launcher'] = {'path': str(path), 'sha256': digest(path)}


def _drop_launcher(loc, state):
    part = state.get(STATE_KEY) or {}
    saved = part.get('launcher') if isinstance(part, dict) else None
    if not saved:
        return
    try:
        path = plain(Path(saved['path']))
        if path.is_file() and digest(path) == saved.get('sha256'):
            path.unlink()
    except (OSError, SetupError, KeyError, TypeError):
        pass
    part.pop('launcher', None)


def apply(loc, apps=None):
    """Add the connector to `apps` (default: every app found). One app's refusal never stops the others.
    Returns {app: {'state': 'added'|'kept'|'failed', 'message'?}}."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file) if loc.state_file.exists() else {}
        chosen = [a for a in (apps if apps is not None else found_apps(loc, state)) if a in NAMES
                  and not (a == 'openclaw' and full_openclaw(state))]
        results = {}
        if chosen:
            _put_launcher(loc, state)
            write_json(loc.state_file, state)
        for app in chosen:
            try:
                done = _install_openclaw(loc, state) if app == 'openclaw' else _install_json(loc, state, app)
                results[app] = {'state': 'added' if done['changed'] else 'kept'}
            except SetupError as error:
                results[app] = {'state': 'failed', 'message': str(error), 'remedy': getattr(error, 'remedy', None)}
            except OSError as error:
                results[app] = {'state': 'failed', 'message': f'{NAMES[app]}’s settings could not be changed ({type(error).__name__}).'}
            except Exception as error:  # noqa: BLE001 - one app never fails the run (7.2 review, finding 5)
                results[app] = {'state': 'failed', 'message': f'{NAMES[app]}: Setup could not add the search connector ({type(error).__name__}).'}
        state.setdefault(STATE_KEY, {})['last_run'] = {k: v['state'] for k, v in results.items()}
        write_json(loc.state_file, state)
        return results


def refresh(loc):
    """After an update: the apps Setup added it to that still hold exactly its entry get this release's launch line.
    An app that is gone, or whose entry the person took out or changed, is left as it is and no longer tracked:
    an update never puts back what the person removed (7.2 review, finding 2)."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file) if loc.state_file.exists() else {}
        records = _records(state)
        keep, dropped = [], False
        for app in [a for a in list(records) if a in NAMES]:
            try:
                ours = _still_ours(loc, app, records[app])
            except Exception:  # noqa: BLE001 - cannot tell now: left for the next run
                ours = None
            if ours:
                keep.append(app)
            elif ours is False:
                del records[app]
                dropped = True
        if dropped:
            if not records:
                _drop_launcher(loc, state)
                state.pop(STATE_KEY, None)
            write_json(loc.state_file, state)
    return apply(loc, keep) if keep else {}


def remove(loc, apps=None):
    """Take the connector out of `apps` (default: every app Setup added it to). Returns the warnings."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file) if loc.state_file.exists() else {}
        return remove_locked(loc, state, apps)


def remove_locked(loc, state, apps=None):
    """remove() for a caller that already holds Setup's lock and this `state` (Uninstall)."""
    records = _records(state)
    warnings = []
    for app in [a for a in list(records) if apps is None or a in apps]:
        record = records[app]
        try:
            warning = _remove_openclaw(loc, record) if record.get('kind') == 'openclaw' else _remove_json(loc, state, app, record)
        except Exception as error:  # noqa: BLE001 - one app never stops the others
            warning = f'Kept {NAMES.get(app, app)}’s settings as they are ({type(error).__name__}).'
        if warning:
            warnings.append(warning)
        del records[app]
        project_access.forget_app(state, app)      # 7.2.1: adding it again starts with no projects
        write_json(loc.state_file, state)
    if not records and STATE_KEY in state:
        _drop_launcher(loc, state)
        state.pop(STATE_KEY, None)
        write_json(loc.state_file, state)
    return warnings


def status(loc, state):
    """{'found': [...], 'added': [...], 'missing': [...]} : the apps found, those Setup added it to and still hold
    its entry, and those it added it to whose entry is gone or changed."""
    found = found_apps(loc, state)
    records = _records(state)
    added, missing = [], []
    for app, record in records.items():
        ok = False
        try:
            if record.get('kind') == 'json':
                doc, _ = _read(plain(Path(record['path'])))
                ok = _servers(doc, Path(record['path'])).get(NAME) == record.get('installed')
            else:
                ok = not record.get('pending')       # OpenClaw is asked only when something changes
        except (OSError, SetupError, KeyError, TypeError):
            ok = False
        (added if ok else missing).append(app)
    order = {a: i for i, a in enumerate(ORDER)}
    # 7.2.1: the projects each app may search (names as Setup shows them), for every app with a list or a connector.
    chosen = {app: [project_name(state, key) for key in project_access.allowed(state, app)]
              for app in [*records, project_access.OTHER] if app in NAMES or app == project_access.OTHER}
    return {'found': found, 'added': sorted(added, key=order.get), 'missing': sorted(missing, key=order.get),
            'available': [a for a in found if a not in records], 'projects': chosen}


def finish_status(st, last_run=None):
    """The What's left row: {'state', 'title', 'detail', 'buttons'}."""
    names = lambda apps: ', '.join(NAMES[a] for a in apps)          # noqa: E731
    failed = [a for a, s in (last_run or {}).items() if s == 'failed']
    chosen = st.get('projects') or {}
    if st['added']:
        parts = []
        for app in st['added']:
            projects = chosen.get(app) or []
            parts.append(f'{NAMES[app]} searches ' + (', '.join(projects) if projects else 'no project yet (choose them)'))
        detail = '; '.join(parts) + '. Read-only: they can never save.'
        if st['missing']:
            detail += f' {names(st["missing"])}: the entry Setup added is gone or was changed.'
        if failed:
            detail += f' Not added to {names(failed)} (see the log).'
        buttons = ['choose', 'copy', 'remove'] + (['add'] if st['available'] else [])
        state = 'done' if all(chosen.get(app) for app in st['added']) else 'info'
        return {'state': state, 'title': 'Other AI apps can search memory', 'detail': detail, 'buttons': buttons}
    if st['available']:
        return {'state': 'info', 'title': 'Other AI apps can search memory (read-only)',
                'detail': f'Found {names(st["available"])}. Add the search connector, then choose which projects each app may '
                          'search (none until you do); they can never save. Copy settings gives the entry for any other app.',
                'buttons': ['add', 'copy']}
    return {'state': 'info', 'title': 'Other AI apps can search memory (read-only)',
            'detail': 'No other AI app found that Setup can add it to. Copy settings gives the entry to paste into an app '
                      'with MCP support (its “mcpServers” settings).', 'buttons': ['copy']}


def uninstall_note(warnings):
    if not warnings:
        return None
    return 'Search connector: ' + ' '.join(warnings)
