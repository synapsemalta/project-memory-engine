# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.8.0 review fixes: stopping an Install / update run, and Retry.

A stop never lands inside a project: once a project has started, every selected app is finished, then the run stops
before the next project (a stop between two apps left one app set up and the other never written, and neither Retry
nor a fresh run could finish it). Retry skips the projects this run already finished and reads the others again, so
what Setup itself changed never counts as "changed since it was selected". A stop takes effect at every step boundary
to the end of the run (after the last app, after the last project, in the notes step, in the last small steps); the
finish page is only for a run that was not stopped; and every sentence shown after a stop is true for where it
stopped. Disposable folders and offscreen Qt only; the project helper and the engine's install are stand-ins, except
in the one test that runs the real project helper.
"""
import json
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from pmsetup import ENGINE_VERSION, VERSION, project_setup, search_model, search_vectors
from pmsetup.project_setup import NOT_STARTED, ProjectSetup, record_stop, stop_point
from pmsetup.projects import inspect_project
from pmsetup.system import (Cancelled, Host, RETRY_HINT, SetupError, read_json, stop_details, stop_groups, stopped_text,
                            write_json)

PROJECTS_STEP = 'Back up and update the selected projects'
MODEL = search_model.DEFAULT_MODEL


def old_project(loc, name):
    """A project on an earlier version, as the list shows it (Setup will: Update)."""
    folder = loc.home / 'Projects' / name
    (folder / 'project_memory').mkdir(parents=True)
    (folder / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': '7.0.0'}))
    return folder


class Helper:
    """Stands in for the project helper (activate.py): an update writes the new version and one marker per app, a plan
    says what is left. `stop_at` clicks Stop while that (project, app) is being set up. With `loc`, an update also
    puts the project in Setup's list, as the real helper does."""

    def __init__(self, cancel=None, stop_at=None, fail_at=None, loc=None):
        self.cancel, self.stop_at, self.fail_at, self.applied, self.loc = cancel, stop_at, fail_at, [], loc

    def __call__(self, args, **kwargs):
        args = [str(a) for a in args]
        root, host = Path(args[args.index('--project') + 1]), args[args.index('--host') + 1]
        marker = root / f'set-up-for-{host}'
        if '--apply' in args:
            if self.fail_at == (root.name, host):
                self.fail_at = None
                return SimpleNamespace(returncode=1, stdout=json.dumps({'ok': False, 'code': 'FIXTURE_REFUSED',
                                                                         'message': 'the helper refused once'}))
            (root / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': ENGINE_VERSION}))
            marker.write_text('set up')
            if self.loc is not None:
                state = read_json(self.loc.state_file)
                entry = state.setdefault('projects', {}).setdefault(str(root), {'hosts': [], 'blocks': {}})
                entry['hosts'] = sorted(set(entry['hosts']) | {host})
                write_json(self.loc.state_file, state)
            self.applied.append((root.name, host))
            if self.stop_at == (root.name, host):
                self.cancel.set()
            return SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'state': 'installed'}))
        return SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'state': 'already_current'
                                                                 if marker.exists() else 'update'}))


def batch(loc, helper, cancel=None, run_id='run-one', **kwargs):
    return ProjectSetup(loc, cancel=cancel, idle_probe=lambda *a: [], runner=helper, run_id=run_id, **kwargs)


# ── a stop never lands inside a project ──────────────────────────────────────────────────────────────────

def test_a_stop_between_two_apps_finishes_the_project_then_stops_before_the_next(loc):
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'projects': {},
                                'operation': {'mode': 'install', 'state': 'ready_for_host_activation'}})
    alpha, beta = old_project(loc, 'Alpha'), old_project(loc, 'Beta')
    rows = [inspect_project(alpha), inspect_project(beta)]
    cancel = threading.Event()
    helper = Helper(cancel, stop_at=('Alpha', 'codex'))          # Stop clicked while Alpha's first app is set up
    with pytest.raises(Cancelled):
        batch(loc, helper, cancel).apply(rows, ['codex', 'claude-code'])
    assert helper.applied == [('Alpha', 'codex'), ('Alpha', 'claude-code')], 'both apps of the started project'
    assert (alpha / 'set-up-for-claude-code').is_file() and not (beta / 'set-up-for-codex').exists()
    state = read_json(loc.state_file)
    first, second = state['project_results']
    assert first['state'] == 'installed' and set(first['hosts']) == {'codex', 'claude-code'}
    assert second == {'project': str(beta), 'name': 'Beta', 'state': 'pending', 'message': NOT_STARTED}
    assert state['project_run'] == 'run-one'
    # Setup's own record of the stop: where, and what each project had (names only)
    stopped = state['operation']['stopped']
    assert state['operation']['state'] == 'paused' and state['last_error']['code'] == 'CANCELLED'
    assert stopped['step'] == 'projects' and stopped['updated'] == ['Alpha'] and stopped['not_started'] == ['Beta']
    details = stop_details(state, 'projects')
    assert stopped_text(PROJECTS_STEP, **details) == (
        'You stopped Setup. Nothing was changed after: Back up and update the selected projects. Your apps are '
        'connected. Set up or updated before you stopped: Alpha (anything already there was backed up first). Not '
        'started: Beta. Your other projects are as they were.')


def test_retry_skips_what_this_run_finished_and_reads_the_rest_again(loc):
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'projects': {},
                                'operation': {'mode': 'install', 'state': 'ready_for_host_activation'}})
    alpha, beta = old_project(loc, 'Alpha'), old_project(loc, 'Beta')
    rows = [inspect_project(alpha), inspect_project(beta)]       # read before the run, as the window has them
    cancel = threading.Event()
    with pytest.raises(Cancelled):
        batch(loc, Helper(cancel, stop_at=('Alpha', 'codex')), cancel).apply(rows, ['codex'])
    # Retry: the same selection (the rows from before the run), the same run
    helper = Helper()
    retry = batch(loc, helper)
    todo, done = retry.resume(rows)
    assert [row['name'] for row in done] == ['Alpha'] and [p.name for p in todo] == ['Beta']
    retry.prepare(todo, ['codex'])                               # no "changed since it was selected"
    results = retry.apply(todo, ['codex'], done=done)
    assert helper.applied == [('Beta', 'codex')], 'Alpha is not done twice'
    assert [(r['name'], r['state']) for r in results] == [('Alpha', 'installed'), ('Beta', 'installed')]
    assert read_json(loc.state_file)['project_results'] == results
    # The old way (the rows from before the run, nothing skipped) refused the project this run had updated itself.
    with pytest.raises(SetupError) as refused:
        batch(loc, Helper()).prepare(rows, ['codex'])
    assert refused.value.code == 'PROJECT_CHANGED'


def test_retry_reads_again_a_project_this_run_began_and_keeps_the_guard_for_the_others(loc):
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'projects': {}})
    alpha, beta, gamma = (old_project(loc, name) for name in ('Alpha', 'Beta', 'Gamma'))
    rows = [inspect_project(alpha), inspect_project(beta), inspect_project(gamma)]
    # Alpha's update fails after Setup changed it; Beta is done; the run never reaches Gamma (stopped).
    first = batch(loc, Helper(), run_id='run-two')
    first._save([{'project': str(alpha), 'name': 'Alpha', 'state': 'needs_attention', 'message': 'refused once'},
                 {'project': str(beta), 'name': 'Beta', 'state': 'installed', 'changed': True, 'hosts': {}},
                 {'project': str(gamma), 'name': 'Gamma', 'state': 'pending', 'message': NOT_STARTED}])
    (alpha / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': '7.1.0'}))  # by Setup
    (gamma / 'project_memory' / 'RELEASE-SCOPE.json').write_text(json.dumps({'release_version': '7.1.0'}))  # elsewhere
    todo, done = batch(loc, Helper(), run_id='run-two').resume(rows)
    assert [row['name'] for row in done] == ['Beta']
    assert todo[0].version == '7.1.0' and todo[0].identity != rows[0].identity, 'the project Setup began: as it is now'
    assert todo[1] is rows[2], 'a project this run never began keeps its selected row'
    with pytest.raises(SetupError) as refused:
        batch(loc, Helper(), run_id='run-two').prepare(todo, ['codex'])
    assert refused.value.code == 'PROJECT_CHANGED' and 'Gamma changed since it was selected' in str(refused.value)
    # Another run's rows (a different id, for example last week's) are never taken for this run's
    todo, done = batch(loc, Helper(), run_id='another-run').resume(rows[1:2])
    assert done == [] and [p.name for p in todo] == ['Beta']


def test_a_stop_while_waiting_for_the_apps_to_close_leaves_the_project_not_started(loc):
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'projects': {},
                                'operation': {'mode': 'install', 'state': 'ready_for_host_activation'}})
    alpha, beta = old_project(loc, 'Alpha'), old_project(loc, 'Beta')
    cancel = threading.Event()
    helper = Helper()

    def busy(projects, hosts):
        cancel.set()                                             # Stop clicked while Setup waits for Codex to close
        return [{'pid': 7, 'name': 'Codex'}]
    setup = ProjectSetup(loc, cancel=cancel, idle_probe=busy, runner=helper, run_id='run-three')
    with pytest.raises(Cancelled):
        setup.apply([inspect_project(alpha), inspect_project(beta)], ['codex'])
    state = read_json(loc.state_file)
    assert helper.applied == [] and [r['state'] for r in state['project_results']] == ['pending', 'pending']
    assert state['operation']['stopped']['not_started'] == ['Alpha', 'Beta']
    assert json.loads((alpha / 'project_memory' / 'RELEASE-SCOPE.json').read_text())['release_version'] == '7.0.0'


def test_a_moved_private_project_is_private_as_soon_as_it_is_set_up(loc):
    """Two projects, the first moved here from a folder where it was private. Stop is clicked while the first is being
    set up and the run is then left. The first project is private at its new folder: its restrictions are carried as
    soon as it is set up, not after the whole step (which a stop skips)."""
    from pmsetup import family_actions, project_access
    old = loc.home / 'Old place' / 'Lantern'; old.mkdir(parents=True)
    lantern, beta = old_project(loc, 'Lantern'), old_project(loc, 'Beta')
    record = lantern / 'project_memory' / 'runtime' / 'move-in.json'
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({'format': 1, 'state': 'complete',
                                  'origin': {'kind': 'move_file', 'from_root': str(old), 'from_system': 'Darwin'}}))
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION,
                                'projects': {str(old): {'hosts': ['codex'], 'name': 'Lantern', 'private': True}},
                                'operation': {'mode': 'install', 'state': 'ready_for_host_activation'}})
    cancel = threading.Event()
    helper = Helper(cancel, stop_at=('Lantern', 'codex'), loc=loc)          # Stop clicked during the first project
    with pytest.raises(Cancelled):
        batch(loc, helper, cancel).apply([inspect_project(lantern), inspect_project(beta)], ['codex'])
    state = read_json(loc.state_file)
    assert project_access.is_private(state['projects'][str(lantern)]), 'private here too, although the run stopped'
    first, second = state['project_results']
    assert first['state'] == 'installed'
    assert first['family_note'] == 'Lantern is private here too, as it was at its old folder.'
    assert second['state'] == 'pending' and str(beta) not in state['projects'], 'the second project was not started'
    assert helper.applied == [('Lantern', 'codex')]
    # The window's own call after the step then finds it done (the carry happens once for each old folder)
    assert family_actions.carry_restrictions(loc, [str(lantern)]) == []


def test_a_problem_in_the_carry_never_loses_the_projects_row(loc, monkeypatch):
    from pmsetup import family_actions
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'projects': {}})
    alpha = old_project(loc, 'Alpha')

    def refuse(loc, projects):
        raise SetupError('SETUP_BUSY', 'Another Project Memory setup is running.')
    monkeypatch.setattr(family_actions, 'carry_restrictions', refuse)
    results = batch(loc, Helper(), run_id='run-five').apply([inspect_project(alpha)], ['codex'])
    assert results[0]['state'] == 'installed' and 'family_note' not in results[0]
    assert read_json(loc.state_file)['project_results'][0]['state'] == 'installed'


def test_an_unexpected_problem_still_leaves_the_projects_row(loc):
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'projects': {}})
    alpha = old_project(loc, 'Alpha')

    def broken(args, **kwargs):
        raise RuntimeError('unforeseen')
    with pytest.raises(RuntimeError):
        batch(loc, broken, run_id='run-four').apply([inspect_project(alpha)], ['codex'])
    row = read_json(loc.state_file)['project_results'][0]
    assert row['state'] == 'needs_attention' and row['code'] == 'PROJECT_SETUP'


def test_the_real_project_helper_stopped_between_two_apps_leaves_no_half_set_up_project(loc, package, private_python):
    """With the real project helper: Stop is clicked while Codex is being set up for the project. Both apps are
    finished (a stop there once left Codex set up and Claude Code's files never written), then the run stops."""
    from pmsetup.system import run
    root = loc.home / 'Studio'; root.mkdir()
    other = loc.home / 'Workshop'; other.mkdir()
    shutil.copytree(loc.bundle / 'pmsetup', loc.release / 'app/pmsetup', ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy2(loc.bundle / 'activate.py', loc.release / 'app/activate.py')
    shutil.copytree(package, loc.release / 'package' / package.name)
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION, 'projects': {},
                                'operation': {'mode': 'install', 'state': 'ready_for_host_activation'}})
    cancel = threading.Event()

    def runtime(args, **kwargs):
        done = run([private_python, *args[1:]], **kwargs)
        if '--apply' in args and '--host' in args and args[args.index('--host') + 1] == 'codex':
            cancel.set()
        return done
    rows = [inspect_project(root), inspect_project(other)]
    with pytest.raises(Cancelled):
        ProjectSetup(loc, cancel=cancel, idle_probe=lambda *a: [], runner=runtime, run_id='real').apply(
            rows, ['codex', 'claude-code'])
    state = read_json(loc.state_file)
    studio, workshop = state['project_results']
    assert studio['state'] == 'installed' and set(studio['hosts']) == {'codex', 'claude-code'}, studio
    assert workshop['state'] == 'pending' and not (other / 'project_memory').exists()
    for name in ('AGENTS.md', '.codex/config.toml', 'CLAUDE.md', '.mcp.json'):
        assert (root / name).is_file(), name
    assert sorted(state['projects'][str(root)]['hosts']) == ['claude-code', 'codex']
    # Retry finishes the project that was not started; the finished one is not touched again
    calls = []

    def again(args, **kwargs):
        calls.append([str(a) for a in args])
        return run([private_python, *args[1:]], **kwargs)
    retry = ProjectSetup(loc, idle_probe=lambda *a: [], runner=again, run_id='real')
    todo, done = retry.resume(rows)
    retry.prepare(todo, ['codex', 'claude-code'])
    results = retry.apply(todo, ['codex', 'claude-code'], done=done)
    assert [r['state'] for r in results] == ['installed', 'installed'], results
    assert not any(str(root) in call for call in calls) and (other / 'CLAUDE.md').is_file()


# ── what is said after a stop ────────────────────────────────────────────────────────────────────────────

def test_only_projects_that_changed_are_called_set_up_or_updated():
    rows = [{'name': 'Alpha', 'project': '/p/a', 'state': 'installed', 'changed': True},
            {'name': 'Quiet', 'project': '/p/q', 'state': 'installed', 'changed': False},
            {'name': 'Delta', 'project': '/p/d', 'state': 'needs_attention'},
            {'name': 'Beta', 'project': '/p/b', 'state': 'pending'}]
    groups = stop_groups(rows)
    assert groups['updated'] == ['Alpha'] and groups['unchanged'] == ['Quiet']
    assert groups['attention'] == ['Delta'] and groups['not_started'] == ['Beta']
    text = stopped_text(PROJECTS_STEP, 'projects', **groups)
    assert text == ('You stopped Setup. Nothing was changed after: Back up and update the selected projects. Your apps '
                    'are connected. Set up or updated before you stopped: Alpha (anything already there was backed up '
                    'first). Already up to date, checked: Quiet. Could not be set up: Delta. Not started: Beta. Your '
                    'other projects are as they were.')
    # A project that needed no change is never called updated or backed up (it was, before).
    quiet = stopped_text(PROJECTS_STEP, 'projects', **stop_groups(rows[1:2]))
    assert 'Already up to date, checked: Quiet.' in quiet and 'updated before' not in quiet and 'backed up' not in quiet
    assert stopped_text(PROJECTS_STEP, 'projects', retry=True, **groups).endswith(' ' + RETRY_HINT)
    assert 'Retry finishes' not in text and 'part-way' not in text and '—' not in text


def test_each_later_stop_has_its_own_true_sentence():
    done = {'updated': ['Alpha'], 'unchanged': [], 'attention': [], 'not_started': []}
    notes = stopped_text('Prepare notes for search by meaning', 'notes', notes_later=['Alpha'], **done)
    assert notes == ('You stopped Setup. Nothing was changed after: Prepare notes for search by meaning. Your apps are '
                     'connected. Set up or updated before you stopped: Alpha (anything already there was backed up '
                     'first). The notes prepared for search by meaning so far are kept. The rest get ready a little at '
                     'a time while each project is used, or all at once with Finish now. Your other projects are as '
                     'they were.')
    failed = stopped_text('Prepare notes for search by meaning', 'notes', notes_failed=['Alpha'], **done)
    assert 'Notes could not be prepared in Alpha; search by keywords works there.' in failed
    last = stopped_text('Prepare notes for search by meaning', 'last_steps', **done)
    assert last.startswith('You stopped Setup during its last small steps. Your apps are connected.')
    assert last.endswith('Its last steps (your saving choices and search in your other AI apps) were not all done.')
    assert 'Nothing was changed after' not in last
    end = stopped_text('Prepare notes for search by meaning', 'end', **done)
    assert end.startswith('You stopped Setup as its last step finished, so everything in this run was done.')
    assert 'not all done' not in end and 'Nothing was changed after' not in end


def test_the_stop_record_is_used_only_for_a_stop_after_the_apps(loc):
    state = {'operation': {'state': 'paused', 'stopped': {'step': 'notes', 'updated': ['Alpha'], 'unchanged': [],
                                                          'attention': [], 'not_started': [], 'notes_later': ['Alpha'],
                                                          'notes_failed': []}},
             'changes_summary': {'integrations_updated': ['codex']},
             'project_results': [{'name': 'Old', 'project': '/p/o', 'state': 'needs_attention'}]}
    details = stop_details(state, 'vectors')
    assert details['stage'] == 'notes' and details['updated'] == ['Alpha'] and details['notes_later'] == ['Alpha']
    assert details['attention'] == [], "an earlier run's rows are not read"
    assert stop_details(state, 'search')['stage'] == 'search', 'a stop before the apps step reads no later record'
    state['operation']['state'] = 'ready_for_host_activation'      # the record of an older stop, since overwritten
    assert stop_details(state, 'integrations') == dict(details, stage='integrations', apps=['codex'], updated=[],
                                                       notes_later=[])
    apps = dict(state, operation={'state': 'paused', 'stopped': {'step': 'apps'}})
    assert stop_details(apps, 'integrations')['apps'] == ['codex']
    # record_stop never starts a state file, and stop_point does nothing until Stop was clicked
    record_stop(loc, 'projects', [])
    assert not loc.state_file.exists()
    stop_point(loc, threading.Event(), 'projects', [])
    stop_point(loc, None, 'projects', [])
    cancel = threading.Event(); cancel.set()
    write_json(loc.state_file, {'format': 2, 'operation': {'mode': 'install', 'state': 'ready_for_host_activation'}})
    with pytest.raises(Cancelled):
        stop_point(loc, cancel, 'last_steps', [{'name': 'Alpha', 'project': '/p/a', 'state': 'installed'}])
    kept = read_json(loc.state_file)['operation']
    assert kept['state'] == 'paused' and kept['stopped']['step'] == 'last_steps' and kept['stopped']['updated'] == ['Alpha']


# ── the engine: a stop during the last app ───────────────────────────────────────────────────────────────

def test_a_stop_during_the_last_app_takes_effect_before_anything_after_it(loc, monkeypatch):
    import pmsetup.engine as module
    from pmsetup import background_watch, codex_doc_limit
    cancel, later = threading.Event(), []
    setup = module.Engine(loc, cancel=cancel)
    monkeypatch.setattr(setup, 'preflight', lambda selected, **kw: None)
    monkeypatch.setattr(setup, 'prepare_release', lambda: loc.bundle)
    monkeypatch.setattr(setup, 'acceptance', lambda package: None)
    monkeypatch.setattr(module, 'integration_current', lambda loc, host, state: False)

    def connect(loc, host, owner):
        cancel.set()                              # Stop clicked while this app, the last one, is being set up
        return {'status': 'installed', 'hooks': 'unverified'}
    monkeypatch.setattr(module, 'install_integration', connect)
    monkeypatch.setattr(background_watch, 'install', lambda *a: later.append('background watcher'))
    monkeypatch.setattr(codex_doc_limit, 'ensure', lambda *a: later.append('codex setting'))
    with pytest.raises(Cancelled):
        setup.install(['codex'], semantic=False)
    state = read_json(loc.state_file)
    assert later == [], 'nothing after that app is changed'
    assert state['operation']['state'] == 'paused' and state['changes_summary']['integrations_updated'] == ['codex']
    details = stop_details(state, 'integrations')
    assert stopped_text('Connect your apps', **dict(details, apps=['Codex'])) == (
        'You stopped Setup. Nothing was changed after: Connect your apps. Connected before you stopped: Codex. Your '
        'other apps and your projects are as they were.')


# ── the notes step ───────────────────────────────────────────────────────────────────────────────────────

def test_a_stop_in_the_notes_step_keeps_what_was_prepared_and_hands_the_rest_over(tmp_path):
    results = [{'name': name, 'project': str(tmp_path / name), 'state': 'installed'} for name in ('A', 'B', 'C')]
    cancel, calls, said = threading.Event(), [], []

    def runner(loc, project, action, *, model, seconds, on_event, cancel):
        calls.append((Path(project).name, action))
        if action == 'plan':
            return {'state': 'handed_over'}
        cancel.set()                              # Stop clicked while the first project's notes are prepared
        return {'state': 'stopped', 'model': MODEL, 'records': 400, 'already_searchable': 100, 'published': 16,
                'to_fill': 300, 'skipped': 0, 'seconds_per_note': 0.04}
    search_vectors.prepare_projects(None, results, MODEL, lambda *a: said.append(a), cancel, runner=runner)
    assert calls == [('A', 'prepare'), ('B', 'plan'), ('C', 'plan')], 'the rest get a plan, as when time runs out'
    assert results[0]['search_vectors']['state'] == 'partly_ready' and results[0]['search_vectors']['ready'] == 116
    assert [r['search_vectors']['state'] for r in results[1:]] == ['later', 'later']
    assert said[-1] == ('vectors', search_vectors.STOPPED_NOTES, 100)
    assert 'notes prepared so far are kept' in search_vectors.STOPPED_NOTES
    assert stop_groups(results)['notes_later'] == ['A', 'B', 'C']
    # Stopped before the first project: every project still gets its plan, and it is said (nothing was, before)
    fresh = [{'name': 'A', 'project': str(tmp_path / 'A'), 'state': 'installed'}]
    calls.clear(); said.clear()
    search_vectors.prepare_projects(None, fresh, MODEL, lambda *a: said.append(a), cancel, runner=runner)
    assert calls == [('A', 'plan')] and fresh[0]['search_vectors'] == {'state': 'later', 'model': MODEL}
    assert said[-1][1] == search_vectors.STOPPED_NOTES


def test_a_plan_that_could_not_be_left_is_said_not_passed_off_as_handed_over(tmp_path):
    results = [{'name': 'A', 'project': str(tmp_path / 'A'), 'state': 'installed'}]
    cancel = threading.Event(); cancel.set()

    def runner(loc, project, action, **kwargs):
        raise SetupError('SEARCH_VECTORS_FAILED', 'The search vector helper stopped without a result.')
    search_vectors.prepare_projects(None, results, MODEL, lambda *a: None, cancel, runner=runner)
    assert results[0]['search_vectors']['state'] == 'needs_attention'
    assert stop_groups(results)['notes_failed'] == ['A']


# ── the window ───────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def settle(app, rounds=12):
    for _ in range(rounds):
        app.processEvents(); time.sleep(0.01)


def fake_install(connected=('codex',)):
    def install(self, selected, *, semantic=True):          # the apps step, as a stand-in that changes nothing
        for stage in ('package', 'tests', 'integrations'):
            self.emit(stage, stage, None)
        self.state['operation'] = {'mode': 'install', 'selected': list(selected), 'state': 'ready_for_host_activation',
                                   'started': time.time()}
        self.state['changes_summary'] = {'integrations_reused': [], 'integrations_updated': list(connected)}
        self.state.pop('last_error', None)
        self.save()
        return self.state
    return install


@pytest.fixture
def run_window(loc, app, monkeypatch):
    """A Setup window whose engine install and project helper are stand-ins; everything else is the real run."""
    from pmsetup import gui
    monkeypatch.setenv('PROJECT_MEMORY_WATCH', '0')     # no background check of every project while these run
    made = {}

    class Batch(gui.ProjectSetup):
        def __init__(self, loc, emit=None, cancel=None, **kwargs):
            made['helper'].cancel = cancel
            super().__init__(loc, emit, cancel, idle_probe=lambda projects, hosts: [], runner=made['helper'], **kwargs)

        def _replace_old_hooks(self, path, hosts):
            return []

        def _move_old_skills(self, path):
            return []
    made['helper'] = Helper()
    made['ran'] = []
    monkeypatch.setattr(gui, 'ProjectSetup', Batch)
    monkeypatch.setattr(gui.Engine, 'install', fake_install())
    monkeypatch.setattr(gui.search_connector, 'apply', lambda loc, apps: (made['ran'].append('connector'), {})[1])
    monkeypatch.setattr(gui.search_connector, 'refresh', lambda loc: (made['ran'].append('refresh'), {})[1])
    monkeypatch.setattr(gui.QMessageBox, 'information', lambda *a, **k: made['ran'].append(('message', a[1])))
    win = gui.SetupWindow(loc, hosts=[Host('codex', 'Codex', True), Host('claude-code', 'Claude Code', True)],
                          auto_hook_check=False)
    win.project_job.wait(5000); settle(app)
    win.selected = ['codex']; win.semantic.setChecked(False); win.model_choice = MODEL
    made['win'] = win

    def run(retry=False):
        win.retry_install() if retry else win.start_install()
        win.job.wait(30000); settle(app)
        if win.project_job is not None:
            win.project_job.wait(5000); settle(app)
    made['run'] = run
    yield SimpleNamespace(**made, gui=gui)
    for job in (win.job, win.project_job):
        if job is not None:
            job.wait(5000)
    win.close(); settle(app)


def test_stop_then_retry_in_the_window_finishes_the_run(loc, run_window):
    win, helper = run_window.win, run_window.helper
    alpha, beta = old_project(loc, 'Alpha'), old_project(loc, 'Beta')
    win.selected_projects = [inspect_project(alpha), inspect_project(beta)]
    helper.stop_at = ('Alpha', 'codex')                          # Stop clicked during Alpha's update
    run_window.run()
    assert win.stage_name.text() == 'You stopped Setup'
    assert win.progress_detail.text() == (
        'You stopped Setup. Nothing was changed after: Back up and update the selected projects. Your apps are '
        'connected. Set up or updated before you stopped: Alpha (anything already there was backed up first). Not '
        'started: Beta. Your other projects are as they were. Retry runs Setup again and keeps what is done.')
    assert win.stage_checks['projects'][0].text().endswith('(stopped here)')
    assert win.retry_button.isVisibleTo(win) and win.leave_button.isVisibleTo(win)
    assert win.pages.currentIndex() == run_window.gui.PAGE_PROGRESS
    assert run_window.ran == [], 'nothing after the projects step ran'
    helper.stop_at = None
    run_window.run(retry=True)                                   # Retry, as the button does
    assert win.pages.currentIndex() == run_window.gui.PAGE_FINISH, win.progress_detail.text()
    assert helper.applied == [('Alpha', 'codex'), ('Beta', 'codex')], 'Alpha is not done twice'
    results = read_json(loc.state_file)['project_results']
    assert [(r['name'], r['state']) for r in results] == [('Alpha', 'installed'), ('Beta', 'installed')]
    assert json.loads((beta / 'project_memory' / 'RELEASE-SCOPE.json').read_text())['release_version'] == ENGINE_VERSION
    assert 'PROJECT_CHANGED' not in win.activity.toPlainText()


def test_a_stop_during_the_last_app_ends_the_run_when_no_project_is_ticked(loc, run_window, monkeypatch):
    win = run_window.win

    def install(self, selected, *, semantic=True):
        state = fake_install()(self, selected, semantic=semantic)
        self.cancel.set()                                        # Stop clicked as the last app is connected
        return state
    monkeypatch.setattr(run_window.gui.Engine, 'install', install)
    win.selected_projects = []
    run_window.run()
    assert win.stage_name.text() == 'You stopped Setup' and win.pages.currentIndex() != run_window.gui.PAGE_FINISH
    assert run_window.ran == [], 'the later steps (chat logs, search in other apps) did not run'
    assert win.progress_detail.text() == (
        'You stopped Setup. Nothing was changed after: Connect your apps. Connected before you stopped: Codex. Your '
        'other apps and your projects are as they were. Retry runs Setup again and keeps what is done.')
    state = read_json(loc.state_file)
    assert state['operation']['state'] == 'paused' and state['operation']['stopped']['step'] == 'apps'


def test_a_stop_during_the_last_project_ends_the_run_after_it(loc, run_window):
    win, helper = run_window.win, run_window.helper
    alpha = old_project(loc, 'Alpha')
    win.selected_projects = [inspect_project(alpha)]
    helper.stop_at = ('Alpha', 'codex')
    run_window.run()
    assert win.stage_name.text() == 'You stopped Setup' and run_window.ran == []
    assert 'Set up or updated before you stopped: Alpha' in win.progress_detail.text()
    assert 'Not started' not in win.progress_detail.text()
    # Diagnostics says the same, also from a window that did not see the run
    from pmsetup.engine import Engine
    report = Engine(loc).diagnostics(test_search=False)
    win.stopped_line = None
    win.display_diagnostics(report)
    text = win.diagnostic_text.toPlainText()
    assert 'Installation: Stopped by you' in text and 'Ready for host activation' not in text
    assert 'Set up or updated before you stopped: Alpha' in text and 'Run Setup again when you are ready.' in text


def test_a_stop_in_the_notes_step_says_so_and_leaves_the_plans(loc, run_window, monkeypatch):
    win = run_window.win
    alpha, beta = old_project(loc, 'Alpha'), old_project(loc, 'Beta')
    win.selected_projects = [inspect_project(alpha), inspect_project(beta)]
    win.semantic.setChecked(True)
    calls = []

    def run_worker(loc, project, action, **kwargs):
        calls.append((Path(project).name, action))
        if action == 'plan':
            return {'state': 'handed_over'}
        win.job.cancel.set()                                     # Stop clicked while Alpha's notes are prepared
        return {'state': 'stopped', 'model': MODEL, 'records': 50, 'already_searchable': 0, 'published': 16,
                'to_fill': 50, 'skipped': 0, 'seconds_per_note': 0.05}
    monkeypatch.setattr(search_vectors, 'run_worker', run_worker)
    run_window.run()
    assert calls == [('Alpha', 'prepare'), ('Beta', 'plan')]
    assert win.stage_name.text() == 'You stopped Setup' and run_window.ran == []
    said = win.progress_detail.text()
    assert 'Nothing was changed after: Prepare notes for search by meaning.' in said
    assert 'The notes prepared for search by meaning so far are kept. The rest get ready a little at a time' in said
    state = read_json(loc.state_file)
    assert state['operation']['stopped']['step'] == 'notes' and state['operation']['stopped']['notes_later'] == ['Alpha', 'Beta']
    assert [r['search_vectors']['state'] for r in state['project_results']] == ['partly_ready', 'later'], 'kept'


def test_a_stop_in_the_last_small_steps_runs_none_of_the_later_ones(loc, run_window, monkeypatch):
    import pmsetup.move_grants as move_grants
    win = run_window.win
    win.selected_projects = [inspect_project(old_project(loc, 'Alpha'))]
    monkeypatch.setattr(move_grants, 'carry', lambda loc, projects: win.job.cancel.set())   # Stop clicked here
    run_window.run()
    assert win.stage_name.text() == 'You stopped Setup' and run_window.ran == [], 'search in other apps did not run'
    said = win.progress_detail.text()
    assert said.startswith('You stopped Setup during its last small steps. Your apps are connected.')
    assert 'were not all done' in said and win.stage_checks['projects'][0].text().startswith('✓')
    assert read_json(loc.state_file)['operation']['stopped']['step'] == 'last_steps'


def test_a_stop_during_the_very_last_step_shows_no_finish_page(loc, run_window, monkeypatch):
    win = run_window.win
    win.selected_projects = [inspect_project(old_project(loc, 'Alpha'))]

    def refresh(loc):
        run_window.ran.append('refresh'); win.job.cancel.set()   # Stop clicked during the last step
        return {}
    monkeypatch.setattr(run_window.gui.search_connector, 'refresh', refresh)
    run_window.run()
    assert run_window.ran == ['refresh']
    assert win.stage_name.text() == 'You stopped Setup' and win.pages.currentIndex() != run_window.gui.PAGE_FINISH
    assert win.progress_detail.text().startswith('You stopped Setup as its last step finished, so everything in this '
                                                 'run was done.')
    monkeypatch.setattr(run_window.gui.search_connector, 'refresh', lambda loc: {})
    run_window.run(retry=True)
    assert win.pages.currentIndex() == run_window.gui.PAGE_FINISH, 'a run that was not stopped ends on the finish page'
    assert run_window.helper.applied == [('Alpha', 'codex')]
