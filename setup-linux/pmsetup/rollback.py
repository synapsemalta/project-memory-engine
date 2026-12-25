# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2: go back to the previous version of Project Memory, keeping everything saved since.

A way back, not just an uninstaller: the previous version may have been good and the new one may have
broken something or proved less effective.

Nothing here is new machinery. Every update keeps the earlier release folder (data/releases/<x.y.z>)
and, in each project, a paired copy of the memory plus every file it replaced
(project_memory/upgrade-audits). The engine's own code-only rollback (UPGRADE.py --rollback, since
6.5) puts the replaced files back exactly and refuses if the memory changes while it works; the
memory itself is never touched, so notes saved after the update stay. The earlier release's own
activator then reconnects each project the way that version did it (its instructions, its
Claude Code and Codex connection) and records its files, so the Cowork connector and the hooks
accept them. Checked with the real 6.7.0 and 6.7.1 packages (tools/rollback_probe_672.py):
files back to 6.7.0, memory written after the update kept, the 6.7.0 activator calls the project
current, and updating to 6.7.1 again works.

The apps' shared connections (hooks, skills, the Cowork plugin) belong to the whole computer, so
every project on this version goes back together, and the earlier Setup reconnects the apps
afterwards with its own Install / update. Until then the apps keep this version's connections,
which serve projects on an earlier version as they always have.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from . import VERSION
from .project_links import project_name
from .system import SetupError, Cancelled, plain, read_json, run, setup_lock, write_json

VERSION_LINE = re.compile(r'''^VERSION\s*=\s*['"](\d+\.\d+\.\d+)['"]''', re.M)


def vt(value):
    return tuple(int(part) for part in value.split('.'))


def engine_version(path):
    """The VERSION line of a memory_v62.py, or None."""
    try:
        match = VERSION_LINE.search(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeError):
        return None
    return match[1] if match else None


def release_python(release, system):
    return release / 'python' / ('python.exe' if system == 'Windows' else 'bin/python3')


def release_package(release):
    packages = [p for p in (release / 'package').glob('*') if p.is_dir()] if (release / 'package').is_dir() else []
    return packages[0] if len(packages) == 1 else None


def previous_release(loc):
    """The newest kept release older than this one that can still run: (version, folder) or None."""
    found = []
    for folder in (loc.data / 'releases').glob('*') if (loc.data / 'releases').is_dir() else ():
        if not re.fullmatch(r'\d+\.\d+\.\d+', folder.name) or vt(folder.name) >= vt(VERSION):
            continue
        if ((folder / 'app/activate.py').is_file() and release_python(folder, loc.system).is_file()
                and release_package(folder) is not None):
            found.append((vt(folder.name), folder.name, folder))
    if not found:
        return None
    _, version, folder = max(found)
    return version, folder


def before_update(project):
    """The engine version a project had before it was updated to this version, from the update's
    own record and the copy of its files: (version, None) or (None, why not)."""
    memory = Path(project) / 'project_memory'
    record_path = memory / 'runtime' / f'upgrade-{VERSION}.json'
    try:
        record = json.loads(record_path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None, f'it was set up with {VERSION}, so there is no earlier version to go back to'
    except (OSError, ValueError):
        return None, 'its update record cannot be read'
    if not isinstance(record, dict) or record.get('state') != 'complete':
        return None, 'its update did not finish; run Install / update for it first'
    rollback = memory / 'runtime' / f'rollback-{VERSION}.json'
    if rollback.is_file():
        try:
            done = json.loads(rollback.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None, 'an earlier go-back record cannot be read'
        if isinstance(done, dict) and done.get('state') != 'complete':
            return None, 'an earlier go-back did not finish'
    audit = Path(str(record.get('audit') or ''))
    try:
        audit = plain(audit)
    except (OSError, ValueError, SetupError):
        return None, 'its update copy is missing'
    if audit.parent != plain(memory / 'upgrade-audits'):
        return None, 'its update copy is not where it should be'
    plan = record.get('file_plan') or {}
    item = (plan.get('files') or {}).get('project_memory/scripts/memory_v62.py') if isinstance(plan, dict) else None
    if not isinstance(item, dict) or not (item.get('before') or {}).get('exists'):
        return None, 'its update copy has no earlier engine'
    version = engine_version(audit / 'prior-files' / 'project_memory/scripts/memory_v62.py')
    return (version, None) if version else (None, 'its earlier engine version cannot be read')


def plan(loc, state=None):
    """What going back would do, and what stands in the way. Reads only."""
    state = read_json(loc.state_file) if state is None else state
    result = {'from': VERSION, 'available': False, 'projects': [], 'blocked': [], 'unchanged': []}
    installed = state.get('product_version')
    if installed != VERSION:
        result['reason'] = (f'This computer has Project Memory {installed} installed, not {VERSION}.' if installed
                            else 'Project Memory is not installed yet.')
        return result
    previous = previous_release(loc)
    if previous is None:
        result['reason'] = 'No earlier version of Project Memory is kept on this computer.'
        return result
    target, folder = previous
    result.update(to=target, release=str(folder))
    for root, entry in sorted((state.get('projects') or {}).items()):
        if not isinstance(entry, dict):
            continue
        project = Path(root); name = project_name(state, root)   # 6.7.4: the name Setup shows everywhere
        hosts = [h for h in (entry.get('hosts') or []) if h in ('codex', 'claude-code', 'cowork')]
        current = engine_version(project / 'project_memory/scripts/memory_v62.py')
        if not project.is_dir() or current is None:
            result['unchanged'].append({'name': name, 'path': root, 'why': 'not found on this computer'})
            continue
        if current != VERSION:
            result['unchanged'].append({'name': name, 'path': root, 'why': f'already on {current}'})
            continue
        if (project / 'project_memory' / 'runtime' / 'moved-out.json').is_file():
            # 6.7.5: an earlier version would not know it moved out and would save again.
            result['unchanged'].append({'name': name, 'path': root,
                                        'why': f'moved to another computer, so it stays read-only on {VERSION}'})
            continue
        earlier, why = before_update(project)
        if earlier is None:
            result['blocked'].append({'name': name, 'path': root, 'why': why})
        elif earlier != target:
            result['blocked'].append({'name': name, 'path': root,
                                      'why': f'it was updated from {earlier}, not {target}'})
        else:
            result['projects'].append({'name': name, 'path': root, 'hosts': hosts})
    if result['blocked']:
        result['reason'] = 'Some projects cannot go back: ' + '; '.join(f'{b["name"]}: {b["why"]}' for b in result['blocked']) + '.'
    elif not result['projects']:
        result['reason'] = f'No project is on {VERSION}.'
    else:
        result['available'] = True
    return result


def _json(output):
    try:
        return json.loads(output)
    except (TypeError, ValueError):
        lines = (output or '').strip().splitlines()
        try:
            return json.loads(lines[-1]) if lines else None
        except ValueError:
            return None


class Rollback:
    """Puts every project of this version back to the previous one, then marks the computer as
    having that version installed, so its own Setup can reconnect the apps."""

    def __init__(self, loc, emit=None, cancel=None, *, runner=run, idle_probe=None):
        import threading
        self.loc = loc
        self.emit = emit or (lambda *args: None)
        self.cancel = cancel or threading.Event()
        self.runner = runner
        self.idle_probe = idle_probe

    def record(self, change):
        # Never held while an activator runs: it takes the same lock.
        with setup_lock(self.loc.data):
            state = read_json(self.loc.state_file)
            change(state)
            write_json(self.loc.state_file, state)

    def env(self):
        return dict(os.environ, MEMORY_DIRECT_IO='1', PYTHONDONTWRITEBYTECODE='1')

    def apply(self, reviewed):
        from types import SimpleNamespace
        from .project_setup import process_blockers, wait_for_idle
        with setup_lock(self.loc.data / 'batch'):
            fresh = plan(self.loc)
            if not fresh['available'] or fresh.get('to') != reviewed.get('to') or \
                    [p['path'] for p in fresh['projects']] != [p['path'] for p in reviewed.get('projects', [])]:
                raise SetupError('ROLLBACK_CHANGED', 'Something changed since you reviewed going back.',
                                 'Close this window and open it again to see what going back would do now.')
            target, release = fresh['to'], Path(fresh['release'])
            projects = fresh['projects']
            hosts = sorted({h for p in projects for h in p['hosts']})
            # The same rule as an update: every app using these projects is closed first.
            wait_for_idle([SimpleNamespace(path=p['path'], name=p['name']) for p in projects], hosts, self.emit,
                          self.cancel, probe=self.idle_probe or process_blockers)
            package = release_package(self.loc.release)
            if package is None:
                raise SetupError('ROLLBACK_PACKAGE', f'The Project Memory {VERSION} files are incomplete.',
                                 'Run Install / update once, then try going back again.')
            done = []
            self.record(lambda state: state.update(rollback={
                'from': VERSION, 'to': target, 'state': 'running', 'started': time.time(),
                'projects': [p['path'] for p in projects], 'done': []}))
            for index, project in enumerate(projects):
                if self.cancel.is_set():
                    raise Cancelled()
                self.emit('rollback', f'Putting {project["name"]} back to {target}', round(index * 80 / len(projects)))
                out = self.runner([self.loc.interpreter, package / 'UPGRADE.py', '--project', project['path'],
                                   '--apply', '--quiesced', '--rollback'], timeout=900, env=self.env())
                value = _json(out.stdout)
                if out.returncode or not isinstance(value, dict) or value.get('state') != 'complete' \
                        or value.get('code_only_rollback') is not True or value.get('prior_memory_preserved') is not True:
                    raise SetupError('ROLLBACK_PROJECT', f'{project["name"]} could not go back to {target}.',
                                     'Its memory and the copy made before the update are kept. Send the Diagnostics report.')
                if engine_version(Path(project['path']) / 'project_memory/scripts/memory_v62.py') != target:
                    raise SetupError('ROLLBACK_VERIFY', f'{project["name"]} did not end up on {target}.',
                                     'Its memory is kept. Send the Diagnostics report.')
                done.append(project['path'])
                # Record its files now (as an activation does), so the Cowork connector and the hooks
                # accept them even if going back stops before the last project.
                from .project_links import remember_project
                def relinked(state, project=project):
                    for host in project['hosts']:
                        if host == 'openclaw':
                            # 7.7.0: OpenClaw has no project files of its own
                            from .project_setup import remember_openclaw
                            remember_openclaw(state, Path(project['path']))
                        else:
                            remember_project(state, Path(project['path']), host)
                    state['rollback'].update(done=list(done))
                self.record(relinked)
            # The earlier version is now this computer's version; its own tools take over from here.
            def earlier(state):
                state['product_version'] = target
                state.pop('operation', None)
                # 7.6.0: on Windows the search service's login item names a release folder: the earlier one now.
                from .startup import repoint_startup
                line = repoint_startup(self.loc, state, release)
                if line:
                    state.setdefault('rollback', {})['startup_note'] = line
                # 7.6.0: the background watcher goes with a release that has none, or names the earlier one.
                from . import background_watch
                line = background_watch.repoint(self.loc, state, release, target)
                if line:
                    state.setdefault('rollback', {})['watcher_note'] = line
                # The Control panel icon leaves the desktop with a release that has none, or starts the earlier one.
                from . import desktop_icon
                line = desktop_icon.repoint(self.loc, state, release, target)
                if line:
                    state.setdefault('rollback', {})['desktop_icon_note'] = line
                # 7.7.0: OpenClaw's plugin and connection leave OpenClaw with a release that has no OpenClaw support,
                # or start the earlier one.
                from . import openclaw_setup
                line = openclaw_setup.repoint(self.loc, state, release, target)
                if line:
                    state.setdefault('rollback', {})['openclaw_note'] = line
            self.record(earlier)
            python, activator = release_python(release, self.loc.system), release / 'app/activate.py'
            openclaw_activator = release / 'app/pmsetup/openclaw_activate.py'
            for index, project in enumerate(projects):
                self.emit('rollback', f'Reconnecting {project["name"]} the {target} way', 80 + round(index * 20 / len(projects)))
                for host in project['hosts']:
                    if host == 'openclaw' and not openclaw_activator.is_file():
                        continue    # an earlier release without OpenClaw support (OpenClaw was taken out above)
                    for apply in (True, False):
                        command = [python, activator, '--host', host, '--project', project['path'],
                                   '--settings-home', self.loc.home] + (['--apply', '--quiesced'] if apply else [])
                        if host == 'openclaw':
                            command = [python, openclaw_activator, '--project', project['path'],
                                       '--settings-home', self.loc.home] + (['--apply', '--quiesced'] if apply else [])
                        out = self.runner(command, timeout=900, env=self.env())
                        value = _json(out.stdout)
                        if out.returncode or not isinstance(value, dict) or value.get('ok') is not True:
                            message = (value or {}).get('message') if isinstance(value, dict) else None
                            raise SetupError('ROLLBACK_RECONNECT',
                                             f'{project["name"]} is back on {target}, but reconnecting it for '
                                             f'{host} stopped' + (f': {message}' if message else '.'),
                                             f'Open Project Memory Setup {target} and choose Install / update for it.')
                        if not apply and value.get('state') != 'already_current':
                            raise SetupError('ROLLBACK_RECONNECT', f'{project["name"]} is back on {target}, but its '
                                             f'{host} connection did not check out.',
                                             f'Open Project Memory Setup {target} and choose Install / update for it.')
            self.record(lambda state: state['rollback'].update(state='complete', ended=time.time()))
            self.emit('rollback', f'Back on {target}', 100)
            return {'to': target, 'projects': [p['name'] for p in projects], 'hosts': hosts}


SKIP = {'node_modules', 'Library', 'site-packages', '__pycache__', 'venv', '.venv', 'build', 'pyinstaller-cache'}
LINUX_START = 'project-memory-setup'       # Linux: the start script at the top of the unpacked download


def find_setup(loc, version, *, roots=None, depth=8, limit=20000):
    """Where a copy of Project Memory Setup <version> is on this computer, or None.
    Mac: an app whose Info.plist says that version. Windows: that version's installer."""
    home = loc.home
    visited = 0
    roots = roots if roots is not None else [Path('/Applications'), home / 'Applications', home / 'Downloads',
                                             home / 'Desktop', home / 'Documents']
    for root in roots:
        if not root.is_dir():
            continue
        stack = [(root, 0)]
        while stack and visited < limit:
            folder, level = stack.pop(); visited += 1
            try:
                children = sorted(folder.iterdir())
            except OSError:
                continue
            for child in children:
                name = child.name
                if loc.system == 'Darwin' and name.endswith('.app') and name.startswith('Project Memory Setup'):
                    try:
                        import plistlib
                        info = plistlib.loads((child / 'Contents/Info.plist').read_bytes())
                    except (OSError, ValueError):
                        continue
                    if info.get('CFBundleShortVersionString') == version:
                        return child
                elif loc.system == 'Windows' and name.lower().startswith(f'project-memory-{version}-windows-setup') \
                        and name.lower().endswith('.exe'):
                    return child
                elif loc.system == 'Linux' and name == f'Project-Memory-{version}-Linux' \
                        and (child / LINUX_START).is_file():
                    return child / LINUX_START
                elif child.is_dir() and not child.is_symlink() and level < depth and not name.startswith('.') \
                        and not name.endswith('.app') and name not in SKIP:
                    stack.append((child, level + 1))
    return None


def open_setup(loc, path):
    """Start that copy as its own program (a Mac would otherwise bring this window forward)."""
    if loc.system == 'Darwin':
        subprocess.Popen(['/usr/bin/open', '-n', str(path)])
    elif loc.system == 'Linux':
        # Linux: the unpacked download's start script, which picks the build for this computer's chip.
        subprocess.Popen(['/bin/sh', str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        os.startfile(str(path))  # noqa: S606 (the person's own copy, chosen by them)
