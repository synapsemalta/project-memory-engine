# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.4: "These projects haven't used the new version yet" on What's left.

For each project set up in this run for Codex or Claude Code, Setup reads the hook records
Diagnostics reads. The step appears when no hook has run since the project was set up, or when
the last run came from the older hook program; Copy check prompt and Check again tick each line
once its run is seen. The engine answers the check prompt with the hook outcome "prompt_check": a
successful run, not a recorded message. Diagnostics and the setup log now name projects alike.
"""
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pmsetup import ENGINE_VERSION, finish_steps, hook_outcomes as outcomes
from pmsetup.project_links import project_name, remember_names
from pmsetup.system import Host, read_json, write_json

CHECK_TEXT = ('[Project Memory check] Please confirm Project Memory is working in this project. '
              'This is a check from Project Memory Setup, not a new task.')


def ring(data, host, folder, *, status='ok', code=None, ago=0.0, event='UserPromptSubmit'):
    entry = outcomes.Ring(data, host, outcomes.project_key(str(folder)), event)
    entry.entry['started_at'] = round(time.time() - ago, 3)
    entry.record(status=status, engine_code=code)


# -- the hook records

def test_prompt_check_is_a_known_engine_code(tmp_path):
    assert 'prompt_check' in outcomes.ENGINE_CODES and outcomes.CHECK == 'prompt_check'
    result = tmp_path / 'r.json'; result.write_text(json.dumps({'code': 'prompt_check', 'output': 'additional_context'}))
    assert outcomes.engine_result(result) == {'engine_code': 'prompt_check', 'output': 'additional_context'}


def test_diagnostics_count_a_check_prompt_as_a_run_not_as_a_lost_message(tmp_path):
    key = outcomes.project_key('/fixture/Studio')
    ring(tmp_path, 'codex', '/fixture/Studio', code='prompt_check', ago=120)
    summary = outcomes.prompt_summary(tmp_path, 'codex', key)
    assert (summary['recent'], summary['failed'], summary['checks']) == (0, 0, 1)
    assert outcomes.prompt_line(tmp_path, 'codex', key) == 'Project Memory check answered 2 min ago; no other message yet'
    assert outcomes.last_ok(tmp_path, 'codex', key) is not None, 'it counts as an observed hook run'
    for _ in range(2):
        # 90 s, not 60: the stamp is rounded to the millisecond and a fast computer read 59.9995 s (7.2.1 Mac checks)
        ring(tmp_path, 'codex', '/fixture/Studio', code='prompt_recorded', ago=90)
    assert outcomes.prompt_line(tmp_path, 'codex', key) == (
        'Last message recorded 1 min ago (2 of the last 2; 1 check prompt answered)')


def test_a_run_since_the_update_and_from_which_program(tmp_path):
    since = time.time() - 300
    folder = '/fixture/Client work'; key = outcomes.project_key(folder)
    assert outcomes.new_version_run(tmp_path, 'codex', key, since) == ('none', None)
    ring(tmp_path, 'codex', folder, code='prompt_recorded', ago=900)          # before the update
    assert outcomes.new_version_run(tmp_path, 'codex', key, since)[0] == 'none'
    ring(tmp_path, 'codex', folder, ago=200)                                  # a chat opened before it
    assert outcomes.new_version_run(tmp_path, 'codex', key, since)[0] == 'older'
    ring(tmp_path, 'codex', folder, code='prompt_check', ago=100)             # a new chat
    seen, at = outcomes.new_version_run(tmp_path, 'codex', key, since)
    assert seen == 'seen' and at == pytest.approx(time.time() - 100, abs=2)
    ring(tmp_path, 'codex', folder, ago=50)                                   # the old chat again
    assert outcomes.new_version_run(tmp_path, 'codex', key, since)[0] == 'older'
    # Calls that did not run, or other events: a session start in a new chat counts.
    other = '/fixture/Other'; other_key = outcomes.project_key(other)
    ring(tmp_path, 'claude-code', other, status='deferred', ago=10)
    assert outcomes.new_version_run(tmp_path, 'claude-code', other_key, since)[0] == 'none'
    ring(tmp_path, 'claude-code', other, event='SessionStart', ago=5)
    assert outcomes.new_version_run(tmp_path, 'claude-code', other_key, since)[0] == 'seen'


def test_a_dispatcher_older_than_6_6_8_left_only_its_note(tmp_path):
    since = time.time() - 300
    key = outcomes.project_key('/fixture/Legacy')
    note = tmp_path / 'hook-observations/claude-code' / (key + '.json'); note.parent.mkdir(parents=True)
    note.write_text(json.dumps({'host': 'claude-code', 'event': 'Stop', 'at': time.time() - 30, 'outcome': 'ran',
                                'exit_code': 0}))
    assert outcomes.new_version_run(tmp_path, 'claude-code', key, since)[0] == 'older'
    note.write_text(json.dumps({'host': 'claude-code', 'at': time.time() - 900, 'outcome': 'ran', 'exit_code': 0}))
    assert outcomes.new_version_run(tmp_path, 'claude-code', key, since)[0] == 'none'


# -- the step's lines

def result(folder, name, *hosts, changed=True, checked_at=None, state='installed'):
    return {'project': str(folder), 'name': name, 'state': state, 'changed': changed, 'version': ENGINE_VERSION,
            'hosts': {host: {'state': 'installed'} for host in hosts},
            'checked_at': time.time() - 60 if checked_at is None else checked_at}


def test_lines_for_the_codex_and_claude_code_projects_of_this_run(tmp_path):
    data = tmp_path / 'data'
    client, site, cowork = tmp_path / 'Projects', tmp_path / 'Site', tmp_path / 'Notes'
    state = {'projects': {str(client): {'hosts': ['codex', 'claude-code']}, str(site): {'hosts': ['claude-code']},
                          str(cowork): {'hosts': ['cowork']}}}
    results = [result(client, 'Project Memory', 'codex', 'claude-code'), result(site, 'Site', 'claude-code'),
               result(cowork, 'Notes', 'cowork'), result(tmp_path / 'Broken', 'Broken', 'codex', state='needs_attention')]
    lines = finish_steps.new_version_lines(data, state, results, since=0)
    assert [(l['name'], l['app'], l['state']) for l in lines] == [
        ('Project Memory', 'Codex', 'none'), ('Project Memory', 'Claude Code', 'none'), ('Site', 'Claude Code', 'none')]
    status = finish_steps.new_version_status(lines)
    assert status['state'] == 'todo' and status['title'] == "These projects haven't used the new version yet"
    assert status['detail'].splitlines() == ['○  Project Memory in Codex: not used yet',
                                             '○  Project Memory in Claude Code: not used yet',
                                             '○  Site in Claude Code: not used yet']
    ring(data, 'codex', client, code='prompt_check', ago=5)
    ring(data, 'claude-code', client, ago=4)
    ring(data, 'claude-code', site, code='prompt_recorded', ago=3)
    status = finish_steps.new_version_status(finish_steps.new_version_lines(data, state, results, since=0))
    assert status['detail'].splitlines() == ['✓  Project Memory in Codex',
                                             '○  Project Memory in Claude Code: its last run used the older version',
                                             '✓  Site in Claude Code']
    ring(data, 'claude-code', client, code='prompt_check', ago=1)
    status = finish_steps.new_version_status(finish_steps.new_version_lines(data, state, results, since=0))
    assert status['state'] == 'done' and status['title'] == 'These projects use the new version'
    assert finish_steps.new_version_status([]) is None
    assert finish_steps.CHECK_PROMPT == CHECK_TEXT


def test_a_project_this_run_did_not_change_counts_earlier_runs(tmp_path):
    data = tmp_path / 'data'; folder = tmp_path / 'Steady'
    state = {'projects': {str(folder): {'hosts': ['codex']}},
             'changes_summary': {'integrations_reused': ['codex'], 'integrations_updated': []}}
    ring(data, 'codex', folder, code='prompt_recorded', ago=3600)
    same = [result(folder, 'Steady', 'codex', changed=False)]
    assert finish_steps.new_version_lines(data, state, same, since=0)[0]['state'] == 'seen'
    state['changes_summary']['integrations_updated'] = ['codex']    # its hook program did change
    assert finish_steps.new_version_lines(data, state, same, since=0)[0]['state'] == 'none'


# -- one name for each project

def test_diagnostics_name_projects_as_the_setup_log_does(loc, monkeypatch):
    import pmsetup.engine as module
    folder = loc.home / 'Projects'; folder.mkdir()
    state = {'format': 2, 'product_version': ENGINE_VERSION, 'files': {}, 'hooks': {},
             'integrations': {'codex': {'status': 'installed', 'hooks': 'awaiting_host_verification'}},
             'projects': {str(folder): {'hosts': ['codex'], 'blocks': {}}}}
    remember_names(state, [result(folder, 'Project Memory', 'codex')])
    assert state['projects'][str(folder)]['name'] == 'Project Memory'
    write_json(loc.state_file, state)
    monkeypatch.setattr(module, 'detect_hosts', lambda loc: [])
    monkeypatch.setattr('pmsetup.legacy.inspect_legacy', lambda loc, selected: [])
    report = json.loads(module.Engine(loc).diagnostics(test_search=False))
    rows = {c['component']: c for c in report['checks']}
    assert rows['Codex hooks']['projects'] == [{'project': 'Project Memory',
                                                'line': 'No hook run seen yet. Start a new chat in this project.'}]
    assert '(Project Memory)' in rows['Project activation']['detail']
    # The setup log names it the same way.
    from pmsetup.setup_log import RunLog
    log = RunLog(loc); log.finish('Completed', projects=[result(folder, 'Project Memory', 'codex')])
    assert '  Project Memory: done' in log.text()
    # The saving switches and going back use it too; a project never named keeps its folder's name.
    from pmsetup.claude_grant import claude_projects
    from pmsetup.cowork_grant import cowork_projects
    state['projects'][str(folder)]['hosts'] = ['claude-code', 'cowork']
    state['projects'][str(loc.home / 'Plain')] = {'hosts': ['cowork']}
    assert [r['name'] for r in claude_projects(state)] == ['Project Memory']
    assert [r['name'] for r in cowork_projects(state)] == ['Plain', 'Project Memory']


def test_names_come_from_the_last_results_before_one_is_kept(tmp_path):
    folder = tmp_path / 'Projects'
    state = {'projects': {str(folder): {'hosts': ['codex']}},
             'project_results': [{'project': str(folder), 'name': 'Project Memory', 'state': 'installed'}]}
    assert project_name(state, str(folder)) == 'Project Memory'
    assert project_name({'projects': {str(folder): {}}}, str(folder)) == 'Projects'
    # A project that needs attention is not renamed.
    state = {'projects': {str(folder): {'hosts': ['codex']}}}
    remember_names(state, [{'project': str(folder), 'name': 'Other', 'state': 'needs_attention'}])
    assert 'name' not in state['projects'][str(folder)]


def test_a_run_keeps_each_name_and_when_the_project_was_set_up(loc):
    from pmsetup.project_setup import ProjectSetup
    from pmsetup.projects import inspect_project
    folder = loc.home / 'Projects'; (folder / 'project_memory').mkdir(parents=True)
    (folder / 'project_memory/RELEASE-SCOPE.json').write_text(json.dumps({'release_version': ENGINE_VERSION}))
    write_json(loc.state_file, {'format': 2, 'projects': {str(folder): {'hosts': ['codex'], 'blocks': {}}}})
    project = inspect_project(folder, name='Project Memory')
    runner = lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'state': 'already_current'}))
    before = time.time()
    results = ProjectSetup(loc, runner=runner, idle_probe=lambda p, h: []).apply([project], ['codex'])
    assert results[0]['state'] == 'installed' and before <= results[0]['checked_at'] <= time.time()
    state = read_json(loc.state_file)
    assert state['projects'][str(folder)]['name'] == 'Project Memory'
    assert state['project_results'][0]['checked_at'] == results[0]['checked_at']


# -- the step in the window

@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def finished(loc, app, results, selected=('codex', 'claude-code')):
    from pmsetup.gui import SetupWindow
    from pmsetup.projects import inspect_project
    win = SetupWindow(loc, hosts=[Host(k, finish_steps.SHORT[k], True) for k in ('codex', 'claude-code', 'cowork')],
                      auto_hook_check=False)
    win.project_job.wait(5000); app.processEvents()
    state = {'format': 2, 'integrations': {k: {'status': 'installed'} for k in selected},
             'projects': {r['project']: {'hosts': list(r['hosts']), 'blocks': {}, 'name': r['name']} for r in results},
             'project_results': results}
    write_json(loc.state_file, state)
    for r in results:
        Path(r['project']).mkdir(parents=True, exist_ok=True)
    win.selected = list(selected); win.selected_projects = [inspect_project(Path(r['project'])) for r in results]
    win.installed(state); win.show(); app.processEvents()
    return win


def test_the_step_lists_copies_checks_again_and_completes(loc, app):
    client, site = loc.home / 'Projects', loc.home / 'Site'
    win = finished(loc, app, [result(client, 'Project Memory', 'codex', 'claude-code'), result(site, 'Site', 'claude-code')])
    step = win.step_new_version
    assert step.isVisible() and step.state == 'todo' and step.title.text() == "These projects haven't used the new version yet"
    assert step.detail.text().splitlines() == ['○  Project Memory in Codex: not used yet',
                                               '○  Project Memory in Claude Code: not used yet',
                                               '○  Site in Claude Code: not used yet']
    assert win.new_version_hint.isVisible() and win.new_version_hint.text() == (
        'Open a new chat in each project and paste the check prompt. In Codex, the first chat may ask you to allow '
        'Project Memory first.')
    left = win.finish_text.text()
    QTest.mouseClick(win.check_prompt_button, Qt.MouseButton.LeftButton); app.processEvents()
    assert QApplication.clipboard().text() == CHECK_TEXT and win.check_prompt_button.text() == 'Copied ✓'
    ring(loc.data, 'codex', client, code='prompt_check', ago=1)
    QTest.mouseClick(win.check_again_button, Qt.MouseButton.LeftButton); app.processEvents()
    assert step.detail.text().splitlines()[0] == '✓  Project Memory in Codex' and step.state == 'todo'
    assert win.check_again_button.text() == 'Checked ✓', 'the click says it looked'
    ring(loc.data, 'claude-code', client, code='prompt_check', ago=1)
    ring(loc.data, 'claude-code', site, code='prompt_recorded', ago=1)
    QTest.mouseClick(win.check_again_button, Qt.MouseButton.LeftButton); app.processEvents()
    assert step.state == 'done' and step.title.text() == 'These projects use the new version'
    assert all(line.startswith('✓') for line in step.detail.text().splitlines())
    assert step.isVisible() and not win.check_prompt_button.isVisible() and not win.check_again_button.isVisible()
    assert not win.new_version_hint.isVisible() and win.finish_text.text() != left
    win.close(); app.processEvents()


def test_no_step_when_every_project_already_ran_or_has_no_hooks(loc, app):
    client = loc.home / 'Projects'
    ring(loc.data, 'codex', client, code='prompt_recorded', ago=1)
    win = finished(loc, app, [result(client, 'Project Memory', 'codex', checked_at=time.time() - 30)], ('codex',))
    assert win.step_new_version.isHidden()
    win.close(); app.processEvents()
    win = finished(loc, app, [result(loc.home / 'Notes', 'Notes', 'cowork')], ('cowork',))
    assert win.step_new_version.isHidden()
    win.close(); app.processEvents()
