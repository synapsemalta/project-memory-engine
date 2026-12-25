# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Selected-project setup using the tested activator; no model turns or implicit trust."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

import psutil

from . import ENGINE_VERSION
from .projects import inspect_project
from .system import SetupError, Cancelled, plain, read_json, write_json, run, setup_lock, stop_groups, path_key


def process_blockers(projects, hosts, *, processes=None, current_pid=None, username=None):
    """Observe only. Never kill apps, answer dialogs, or claim an unobserved idle state."""
    current_pid = os.getpid() if current_pid is None else current_pid
    username = psutil.Process().username() if username is None else username
    wanted = set(hosts)
    roots = [os.path.normcase(str(plain(Path(p.path)) / 'project_memory')) for p in projects]
    names = {'codex', 'codex.exe', 'chatgpt', 'chatgpt.exe'} if 'codex' in wanted else set()
    if wanted & {'claude-code', 'cowork'}:
        names |= {'claude', 'claude.exe'}
    found = []
    try:
        source = processes if processes is not None else psutil.process_iter(['pid', 'name', 'username', 'cmdline', 'cwd', 'status'])
        for process in source:
            info = process if isinstance(process, dict) else process.info
            if info.get('pid') == current_pid or info.get('username') not in (username, None):
                continue
            # 7.1: a process that has already exited and only waits for its parent to collect it
            # (a zombie) runs nothing and holds no files, but its command line can't be read: it never blocks.
            if info.get('status') in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD):
                continue
            name = (info.get('name') or '').lower()
            args = info.get('cmdline')
            if name in names:
                found.append({'pid': info['pid'], 'name': info.get('name') or 'Connected app'})
                continue
            if not args:
                if name.startswith(('python', 'pypy', 'node')) and info.get('username') == username:
                    raise SetupError('PROCESS_INSPECTION', 'A running helper could not be checked.',
                                     'Finish its work and close it before updating project memory.')
                continue
            normalized = [os.path.normcase(str(arg)) for arg in args]
            cwd=info.get('cwd')
            if cwd:
                normalized += [os.path.normcase(os.path.abspath(os.path.join(cwd,arg))) for arg in args if isinstance(arg,str) and not os.path.isabs(arg) and 'project_memory' in arg]
            memory_program=any(Path(arg).name in {'project_memory_server.py','memory_db.py','native_hook_adapter.py','continuity_hook.py','checkpoint.sh'} for arg in args if isinstance(arg,str))
            roots_only=[os.path.normcase(p.path) for p in projects]
            bound_root=memory_program and any(arg in roots_only for arg in normalized)
            legacy_cli='claude-code' in wanted and any('@anthropic-ai/claude-code/' in arg.replace('\\','/') for arg in normalized)
            if legacy_cli or bound_root or any(arg == root or arg.startswith(root + os.sep) for arg in normalized for root in roots):
                found.append({'pid': info['pid'], 'name': info.get('name') or 'Project Memory helper'})
    except (psutil.Error, OSError) as error:
        raise SetupError('PROCESS_INSPECTION', 'Setup could not check running memory connections.',
                         'Close the selected apps and retry. No project upgrade has started.') from error
    return found


APP_NAMES = {'codex': 'Codex', 'codex.exe': 'Codex', 'chatgpt': 'Codex', 'chatgpt.exe': 'Codex',
             'claude': 'Claude', 'claude.exe': 'Claude'}

# 7.3: right after a project is installed or updated, Setup builds the words part of its
# checkpoint search with the engine's own code (pmsetup/checkpoint_search.py, run in the private Python; that
# file says how it keeps the background chores' rules and locks). It never fails the update.
CHECKPOINT_SEARCH_SECONDS = 20.0     # one project, at most (about a second for 1,800 checkpoints)
CHECKPOINT_SEARCH_BUDGET = 120.0     # all projects of one run together; the background chores do what is left
CHECKPOINT_SEARCH_LOCK_WAIT = 10.0   # waiting for a background step that holds the project's chores lock
CHECKPOINT_SEARCH_GRACE = 30.0       # the helper's start and its last count, on top of its own time
# What a project's line keeps of the helper's answer: counts, states and codes, never text from a checkpoint.
CHECKPOINT_SEARCH_STATES = ('ready', 'building', 'busy', 'blocked', 'switched_off', 'later', 'error')
CHECKPOINT_SEARCH_FIELDS = {'state': str, 'checkpoints': int, 'indexed': int, 'added': int, 'texts': int,
                            'texts_with_meaning': int, 'meaning': str, 'reason': str, 'error_code': str}


def checkpoint_search_summary(value, seconds=None):
    """The helper's answer as a project's line keeps it: the known fields, of the right type, only."""
    if not isinstance(value, dict) or value.get('state') not in CHECKPOINT_SEARCH_STATES:
        value = {'state': 'error', 'error_code': 'HELPER_RESPONSE'}
    out = {}
    for key, kind in CHECKPOINT_SEARCH_FIELDS.items():
        item = value.get(key)
        if kind is int and type(item) is int and item >= 0:
            out[key] = item
        elif kind is str and isinstance(item, str) and re.fullmatch(r'[A-Za-z0-9_]{1,40}', item):
            out[key] = item
    if seconds is not None:
        out['seconds'] = round(seconds, 1)
    return out


def waiting_message(blockers, until, minutes=0, *, windows=None):
    """6.6.5 Windows build 3 (W11): name the apps, say where a closed app may still run,
    and say how long Setup keeps waiting. On Windows the Codex app runs as ChatGPT.exe."""
    windows = os.name == 'nt' if windows is None else windows
    processes = sorted({item['name'] for item in blockers})
    apps = sorted({APP_NAMES.get(name.lower(), 'a Project Memory helper') for name in processes})
    who = ' and '.join(apps)
    if minutes:
        return f'Still waiting for {who} to close ({minutes} min so far). Setup waits until {until}.'
    where = ('it may still be running near the clock: right-click its icon there and choose Quit'
             if windows else 'quit it from its menu or by right-clicking its Dock icon')
    return (f'Waiting for {who} to close ({", ".join(processes)}). If its window is already closed, '
            f'{where}. Setup continues by itself and waits until {until}.')


def wait_for_idle(projects, hosts, emit, cancel, *, probe=process_blockers, timeout=900):
    deadline = time.monotonic() + timeout
    started = time.monotonic()
    until = time.strftime('%H:%M', time.localtime(time.time() + timeout))
    previous = None; reported_minute = 0
    while True:
        if cancel.is_set(): raise Cancelled()
        blockers = probe(projects, hosts)
        if not blockers: return
        names = ', '.join(sorted({item['name'] for item in blockers}))
        minute = int((time.monotonic() - started) // 60)
        if names != previous:
            emit('waiting', waiting_message(blockers, until), None)
            previous = names; reported_minute = minute
        elif minute > reported_minute:
            # A sign of life once a minute: the text above only changes with the apps.
            emit('waiting', waiting_message(blockers, until, minute), None)
            reported_minute = minute
        if time.monotonic() >= deadline:
            raise SetupError('PROJECTS_IN_USE', 'The selected apps are still using project memory.',
                             'Close them when convenient, then choose Resume setup.')
        cancel.wait(2)


def remember_openclaw(state, project):
    """7.7.0: Setup's record of a project set up for OpenClaw: the app, the engine's helpers as installed and the managed
    AGENTS.md block. OpenClaw has no project files of its own (no .codex, .mcp.json or CLAUDE.md), so none is recorded
    (project_links.remember_project would record Claude Code's for any app but Codex)."""
    from .project_links import BEGIN, END, block
    from .system import digest
    project = plain(Path(project))
    entry = state.setdefault('projects', {}).setdefault(str(project), {'hosts': [], 'blocks': {}})
    if 'openclaw' not in entry['hosts']:
        entry['hosts'].append('openclaw')
    entry.setdefault('set_up_ms', {}).setdefault('openclaw', int(time.time() * 1000))
    scripts = project / 'project_memory/scripts'
    entry['engine_scripts'] = {p.name: digest(p) for p in scripts.glob('*.py') if p.is_file()}
    entry['engine_assets'] = {name: digest(scripts / name) for name in
                              ('handoff_qualification.json', 'handoff_numerical_policy.json') if (scripts / name).is_file()}
    agents = project / 'AGENTS.md'
    value = block(agents.read_text(encoding='utf-8'), BEGIN, END) if agents.is_file() else None
    if value:
        entry.setdefault('blocks', {})['AGENTS.md'] = {'text': value, 'scope': 'shared'}
    return entry


# What the row of a project says when the person stopped the run before that project was started.
NOT_STARTED = 'Not started: Setup was stopped before this project.'


def record_stop(loc, step, results=()):
    """Setup's own record of a run the person stopped once the apps were connected: the step where the stop took
    effect and what each selected project had by then (names only, system.stop_groups). Engine.install records a
    stop inside itself the same way (operation 'paused'); without this a run stopped later read as a finished
    installation in Diagnostics. Never raises, and never starts a state file: the stop matters more than its record."""
    try:
        with setup_lock(loc.data):
            if not loc.state_file.exists():
                return
            state = read_json(loc.state_file)
            operation = state.get('operation') if isinstance(state.get('operation'), dict) else {}
            operation.update(state='paused', stopped={'step': step, **stop_groups(results)})
            state['operation'] = operation
            stop = Cancelled()
            state['last_error'] = {'code': stop.code, 'message': str(stop), 'remedy': stop.remedy}
            write_json(loc.state_file, state)
    except (SetupError, OSError, ValueError):
        pass


def stop_point(loc, cancel, step, results=()):
    """A step boundary of an Install / update run after the apps are connected. When the person has clicked Stop,
    the run ends here, before the next step starts: the stop is recorded (record_stop) and Cancelled is raised.
    `step` is the step that just finished (system.STOP_STEPS), `results` the run's project rows so far."""
    if cancel is not None and cancel.is_set():
        record_stop(loc, step, results)
        raise Cancelled()


class ProjectSetup:
    def __init__(self, loc, emit=None, cancel=None, *, idle_probe=process_blockers, runner=run, run_id=None):
        self.loc = loc
        self.emit = emit or (lambda *args: None)
        self.cancel = cancel or threading.Event()
        self.idle_probe = idle_probe
        self.runner = runner
        self.checkpoint_search_spent = 0.0    # seconds of this run's CHECKPOINT_SEARCH_BUDGET used so far
        # One Install / update and its retries share an id, kept with the saved rows: Retry tells this run's own
        # rows from an earlier run's by it (resume).
        self.run_id = run_id or uuid.uuid4().hex

    def _call(self, project, host, *, apply=False):
        command = [self.loc.interpreter, self.loc.release / 'app/activate.py', '--host', host, '--project', project, '--settings-home', self.loc.home]
        if host == 'openclaw':
            # 7.7.0: the same project memory, with no other app's project files (pmsetup/openclaw_activate.py)
            command = [self.loc.interpreter, self.loc.release / 'app/pmsetup/openclaw_activate.py', '--project', project,
                       '--settings-home', self.loc.home]
        if apply: command += ['--apply', '--quiesced']
        result = self.runner(command, timeout=600 if apply else 120,
                             env=dict(os.environ, MEMORY_DIRECT_IO='1', PYTHONDONTWRITEBYTECODE='1'))
        try:
            value = json.loads(result.stdout)
        except (ValueError, TypeError) as error:
            raise SetupError('PROJECT_RESPONSE', 'The project helper did not return a complete result.',
                             'Keep the project backups and inspect its setup report before retrying.') from error
        if not isinstance(value,dict):
            raise SetupError('PROJECT_RESPONSE','The project helper returned an invalid result.')
        if result.returncode or value.get('ok') is not True or value.get('error'):
            error = value.get('error')
            if isinstance(error, dict): message = error.get('message', 'Project setup could not finish.')
            else: message = str(error or value.get('message') or 'Project setup could not finish.')
            raise SetupError(value.get('code', 'PROJECT_SETUP'), message,
                             value.get('remedy', 'Review this project’s result before retrying. Other project memories are preserved.'))
        return value

    def prepare(self, projects, hosts):
        """Reinspect selected roots, then wait without making global or project changes."""
        if not projects: return
        for project in projects:
            observed = inspect_project(Path(project.path))
            if not observed.selectable or observed.identity != project.identity:
                raise SetupError('PROJECT_CHANGED', f'{project.name} changed since it was selected.',
                                 'Refresh the project list and review its current state.')
        # Global setup can preserve the running host; idle is required only for an actual project change.

    def resume(self, projects):
        """Retry after a stop or a failure, with the same selection: (the projects still to do, the rows of those
        this run already finished). A finished project is not touched again. Every other project is read again from
        disk. One this run itself began (its row says it could not be set up) is taken as it is now, so what Setup
        changed in it never counts as "changed since it was selected". One this run never began must still be as it
        was when it was ticked: after a change made elsewhere it keeps its selected row, and prepare() refuses it as
        before."""
        try:
            state = read_json(self.loc.state_file)
        except SetupError:
            state = {}
        rows = state.get('project_results') if state.get('project_run') == self.run_id else None
        mine = {path_key(row['project']): row for row in rows or []
                if isinstance(row, dict) and isinstance(row.get('project'), str)}
        todo, done = [], []
        for project in projects:
            row = mine.get(path_key(project.path))
            if row is not None and row.get('state') == 'installed':
                done.append(row)
                continue
            fresh = inspect_project(Path(project.path), name=project.name, sources=project.sources, hosts=project.hosts)
            begun = row is not None and row.get('state') == 'needs_attention'
            todo.append(fresh if begun or fresh.identity == project.identity else project)
        return todo, done

    def _stopped(self, results, remaining):
        """The person stopped the run before the projects in `remaining` were started. Each gets a row that says so,
        the rows are saved and the stop is recorded; raises Cancelled."""
        listed = {path_key(row['project']) for row in results if isinstance(row.get('project'), str)}
        for project in remaining:
            if path_key(project.path) not in listed:
                results.append({'project': project.path, 'name': project.name, 'state': 'pending',
                                'message': NOT_STARTED})
        self._save(results)
        record_stop(self.loc, 'projects', results)
        raise Cancelled()

    def apply(self, projects, hosts, done=()):
        """Set up each project for every selected app, one project after the other. A stop takes effect only between
        projects (or while Setup waits for the apps to close, before anything in the project changes): once a project
        has started, all its apps are finished, so a stop never leaves one half set up. `done` are the rows of the
        projects an earlier attempt of this run already finished (resume): they stay in the results, first."""
        results = list(done)
        if not projects: return results
        before, count = len(results), len(results) + len(projects)
        # The global integration stage has its own lock; project activation is serialized here.
        with setup_lock(self.loc.data / 'batch'):
            # Said before the first project, so a stop that comes before any project is known as a stop in this step.
            self.emit('projects', 'Checking the selected projects', round(before * 100 / count))
            for index, project in enumerate(projects):
                place = before + index
                if self.cancel.is_set(): self._stopped(results, projects[index:])
                observed = inspect_project(Path(project.path))
                if not observed.selectable or observed.identity != project.identity:
                    results.append({'project': project.path, 'name': project.name, 'state': 'needs_attention',
                                    'message': 'Project changed after selection. Refresh and review it.'})
                    self._save(results)
                    continue
                self.emit('projects', f'Checking {project.name}', round(place * 100 / count))
                item = {'project': project.path, 'name': project.name, 'state': 'pending', 'hosts': {}}
                results.append(item)
                replaced = []
                began = False     # True once this project's apps are being set up: no stop is taken from then on
                try:
                    # Obtain all plans first. Unknown schemas/conflicts cannot cause a partial first-host upgrade.
                    plans = {host: self._call(project.path, host) for host in hosts}
                    # 6.7.0 Windows build 2 (W25): name any Codex sandbox account allowed on the way.
                    allowed = sorted({name for plan in plans.values() for name in plan.get('codex_sandbox_allowed') or []})
                    if allowed:
                        item['codex_sandbox_allowed'] = allowed
                    needs_change = any(plan.get('state') != 'already_current' for plan in plans.values())
                    if needs_change and project.version==ENGINE_VERSION:
                        raise SetupError('PROJECT_REPAIR_REVIEW','This project has the current version but its files or connections differ.', 'Review its setup details before repairing custom changes.')
                    if needs_change:
                        wait_for_idle([project], hosts, self.emit, self.cancel, probe=self.idle_probe)
                    # No stop is taken from here to the end of this project: every selected app is finished.
                    began = True
                    for host, plan in plans.items():
                        if plan.get('state') == 'already_current':
                            item['hosts'][host] = {'state': 'already_current', 'installation_verified': True}
                            if host in ('cowork', 'openclaw') and not self._linked(project.path, host):
                                # 6.6.6 (W19): Cowork shares Claude Code's project files, so its plan is
                                # already current once Claude Code is set up, and the link --apply records
                                # was never written: no Cowork saving switch, "No project is set up for
                                # Cowork yet". Record that link now. Nothing in the project changes.
                                # 7.7.0: OpenClaw has no project files of its own: the same once the memory is current.
                                self._link(project.path, host)
                                item['hosts'][host]['linked'] = True
                            continue
                        # Recheck immediately before every mutating activator invocation.
                        if self.idle_probe([project], hosts):
                            raise SetupError('PROJECTS_IN_USE', 'An app reopened during setup.', 'Close it and resume setup.')
                        self.emit('projects', f'Backing up and setting up {project.name}', round(place * 100 / count))
                        applied = self._call(project.path, host, apply=True)
                        if applied.get('unfinished_setup_set_aside'):
                            # 6.7.0 Windows build 2 (W24): said on the project's line.
                            item['unfinished_setup_set_aside'] = applied['unfinished_setup_set_aside']
                        check = self._call(project.path, host)
                        if check.get('state') != 'already_current':
                            raise SetupError('PROJECT_VERIFY', 'Installed project files did not pass the final check.',
                                             'Keep its backups and review diagnostics before using this project.')
                        item['hosts'][host] = {'state': applied['state'], 'installation_verified': True}
                        replaced.extend(applied.get('old_project_hooks_replaced') or [])
                    item.update(state='installed', version=ENGINE_VERSION,
                                changed=needs_change, native_connection='reload_required' if needs_change else 'existing_connection_unchanged', hooks='verification_required',
                                # 6.7.4: hook runs from now on are this version's.
                                checked_at=round(time.time(), 3))
                    # 6.6.7 (F40): a project already up to date can still hold older Project Memory
                    # hooks; Claude Code's are replaced here too (Codex's at Allow Project Memory).
                    replaced.extend(self._replace_old_hooks(project.path, hosts))
                    if replaced:
                        item['old_hooks_replaced'] = replaced
                    # 6.6.7 (F41): an older project-level Project Memory skill shadows the current
                    # one; it moves into the project's audit folder (nothing is deleted).
                    moved = self._move_old_skills(project.path)
                    if moved:
                        item['old_skills_moved'] = moved
                except Cancelled:
                    # Stopped while Setup waited for the apps to close: nothing in this project has changed yet.
                    # (Nothing after that takes a stop; if something ever did, the row would not claim "not started".)
                    if began:
                        item.update(state='needs_attention', code='PROJECT_SETUP',
                                    message='Setup was stopped while this project was being set up.',
                                    remedy='Run Install / update again for this project.')
                    else:
                        item.update(state='pending', message=NOT_STARTED)
                    self._stopped(results, projects[index + 1:])
                except (SetupError, OSError, ValueError) as error:
                    item.update(state='needs_attention', code=getattr(error, 'code', 'PROJECT_SETUP'),
                                message=str(error), remedy=getattr(error, 'remedy', 'Review this project before retrying.'))
                except Exception:
                    # Anything unforeseen still fails the run, but this project's row is kept first: Retry then
                    # knows this run began it (resume).
                    item.update(state='needs_attention', code='PROJECT_SETUP',
                                message='Setup hit an unexpected problem while setting up this project.',
                                remedy='Run diagnostics and keep the report before trying again.')
                    self._save(results)
                    raise
                if item['state'] == 'installed':
                    # 7.8.0: a project moved here has the restrictions of its old place from the moment it is set
                    # up, whenever the run stops afterwards.
                    self._carry_restrictions(item)
                    # 7.3: only a project this run installed or updated, after its checks.
                    searched = self.checkpoint_search(project, place, count)
                    if searched is not None:
                        item['checkpoint_search'] = searched
                self._save(results)
                self.emit('projects', f'{place + 1} of {count} projects checked', round((place + 1) * 100 / count))
        return results

    def checkpoint_search(self, project, index=0, count=1):
        """7.3: the words part of this project's checkpoint search, right after its update,
        so search by words reaches every checkpoint at once instead of once its background chores have run.

        The installed release's engine does it in the private Python (pmsetup/checkpoint_search.py), for at
        most CHECKPOINT_SEARCH_SECONDS and this run's CHECKPOINT_SEARCH_BUDGET, holding the project's chores
        lock. Never raises and never changes the project's result: a problem is one state on its line, and
        the background chores carry on. None when the project has no memory store (nothing to search)."""
        if not (Path(project.path) / 'project_memory' / 'memory.sqlite').is_file():
            return None
        left = CHECKPOINT_SEARCH_BUDGET - self.checkpoint_search_spent
        if self.cancel.is_set() or left < 2:
            return checkpoint_search_summary({'state': 'later'})    # paused, or no time left in this run
        seconds = min(CHECKPOINT_SEARCH_SECONDS, left)
        started = time.monotonic()
        try:
            helper = self.loc.release / 'app/pmsetup/checkpoint_search.py'
            packages = [p for p in (self.loc.release / 'package').glob('*') if p.is_dir()]
            if not helper.is_file() or len(packages) != 1:
                return checkpoint_search_summary({'state': 'error', 'error_code': 'HELPER_MISSING'})
            self.emit('projects', f'Preparing checkpoint search for {project.name}', round(index * 100 / max(1, count)))
            command = [self.loc.interpreter, '-I', '-B', helper, '--worker', '--project', project.path,
                       '--package', packages[0], '--seconds', f'{seconds:g}',
                       '--lock-wait', f'{min(CHECKPOINT_SEARCH_LOCK_WAIT, seconds / 2):g}']
            result = self.runner(command, timeout=seconds + CHECKPOINT_SEARCH_GRACE,
                                 env=dict(os.environ, MEMORY_DIRECT_IO='1', PYTHONDONTWRITEBYTECODE='1'))
            lines = [line for line in (getattr(result, 'stdout', None) or '').splitlines() if line.strip()]
            try:
                value = json.loads(lines[-1]) if lines else None
            except ValueError:
                value = None
            return checkpoint_search_summary(value, time.monotonic() - started)
        except SetupError as error:          # the helper did not start, or did not answer in time
            return checkpoint_search_summary({'state': 'error', 'error_code': error.code}, time.monotonic() - started)
        except Exception as error:  # noqa: BLE001 - an optimisation: never a reason to fail the update
            return checkpoint_search_summary({'state': 'error', 'error_code': type(error).__name__},
                                             time.monotonic() - started)
        finally:
            self.checkpoint_search_spent += time.monotonic() - started

    def _carry_restrictions(self, item):
        """A project that was moved here keeps what narrowed its sharing at its old folder (private, kept separate
        from its family), set as soon as the project is set up: a run stopped between two projects, then left, must
        not leave a moved private project shared through its folder until the next run. What the carry has to say
        goes on the project's line (family_note). The window calls the same carry after the whole step; that call
        then finds it done (it happens once for each old folder). A problem here never fails the project: the
        window's call meets it again."""
        try:
            # Loaded by name, on purpose: the activation helper loads this module too (for its look at running
            # apps) but never sets up a batch of projects, so the modules its private Python must carry
            # (activate.RUNTIME_MODULES) stay as they are.
            import importlib
            actions = importlib.import_module(__package__ + '.family_actions')
            actions.note_results([item], actions.carry_restrictions(self.loc, [item['project']]))
        except SetupError:
            pass
        except Exception:  # noqa: BLE001 - the project itself is set up; its row must still be saved
            pass

    def _replace_old_hooks(self, path, hosts):
        from .legacy import replace_old_claude_hooks
        with setup_lock(self.loc.data):
            return replace_old_claude_hooks(self.loc, Path(path), list(hosts))

    def _move_old_skills(self, path):
        from .old_instructions import move_old_skill_folders
        try:
            return move_old_skill_folders(self.loc, Path(path), ENGINE_VERSION)
        except (OSError, SetupError) as error:
            return [{'from': str(path), 'state': 'not_moved', 'error': getattr(error, 'code', type(error).__name__)}]

    def _linked(self, path, host):
        target = os.path.normcase(os.path.abspath(str(path)))
        projects = read_json(self.loc.state_file).get('projects') or {}
        return any(os.path.normcase(os.path.abspath(key)) == target and host in ((entry or {}).get('hosts') or [])
                   for key, entry in projects.items())

    def _link(self, path, host):
        from .project_links import remember_project
        with setup_lock(self.loc.data):
            state = read_json(self.loc.state_file)
            if host == 'openclaw':
                remember_openclaw(state, Path(path))   # no other app's project files are recorded for OpenClaw
            else:
                remember_project(state, Path(path), host)
            write_json(self.loc.state_file, state)

    def _save(self, results):
        # Reload because the activator records its project ownership entries in this same state file.
        from .project_links import remember_names
        with setup_lock(self.loc.data):
            state = read_json(self.loc.state_file)
            state['project_results'] = results
            state['project_run'] = self.run_id    # which run these rows are from (resume)
            remember_names(state, results)   # 6.7.4: Diagnostics names projects as the setup log does
            write_json(self.loc.state_file, state)
