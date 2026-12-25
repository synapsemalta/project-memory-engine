# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.2: go back to the previous version, keeping everything saved.

The engine's own code-only rollback and the earlier release's own activator do the work (checked
end to end with the real 6.7.0 and 6.7.1 packages: tools/rollback_probe_672.py). These tests
cover Setup's part: what going back would do, what stands in the way, the order of the steps,
what is recorded, and the window. Disposable folders, fake runner.
"""
import hashlib
import json
import plistlib
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from pmsetup import VERSION
from pmsetup import rollback
from pmsetup.system import SetupError, read_json, write_json

major, minor, patch = (int(x) for x in VERSION.split('.'))


def _before(major, minor, patch):
    """A version just before this one (7.0.0 comes after 6.7.5, a x.y.0 after x.(y-1).9)."""
    if patch:
        return f'{major}.{minor}.{patch - 1}'
    if (major, minor) == (7, 0):
        return '6.7.5'
    return f'{major}.{minor - 1}.9' if minor else f'{major - 1}.9.9'


PREV = _before(major, minor, patch)
OLDER = _before(*(int(x) for x in PREV.split('.')))


def engine_file(path, version):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"VERSION='{version}'\nAPI_VERSION=2\n")


def release(loc, version, *, complete=True):
    root = loc.data / 'releases' / version
    (root / 'app').mkdir(parents=True)
    if complete:
        (root / 'app/activate.py').write_text('# activator\n')
        python = rollback.release_python(root, loc.system); python.parent.mkdir(parents=True); python.write_text('')
        (root / 'package' / f'MAC_Project_Memory_{version}').mkdir(parents=True)
    return root


def project(loc, name, *, now=VERSION, before=PREV, hosts=('claude-code',), record=True, state='complete'):
    root = loc.home / name
    memory = root / 'project_memory'
    engine_file(memory / 'scripts/memory_v62.py', now)
    (memory / 'scripts/memory_v61.py').write_text('# helper\n')
    if record:
        audit = memory / 'upgrade-audits' / f'{VERSION}-upgrade-20261026-120000-abcd1234'
        if before:
            engine_file(audit / 'prior-files/project_memory/scripts/memory_v62.py', before)
        files = {'project_memory/scripts/memory_v62.py': {'before': {'exists': bool(before)}, 'after': {'exists': True}}}
        runtime = memory / 'runtime'; runtime.mkdir(parents=True, exist_ok=True)
        (runtime / f'upgrade-{VERSION}.json').write_text(json.dumps(
            {'state': state, 'audit': str(audit), 'file_plan': {'format': 1, 'files': files}}))
    st = read_json(loc.state_file)
    st.setdefault('projects', {})[str(root)] = {'hosts': list(hosts), 'blocks': {}}
    write_json(loc.state_file, st)
    return root


def installed(loc, version=VERSION):
    st = read_json(loc.state_file); st.update(format=2, product_version=version); write_json(loc.state_file, st)


@pytest.fixture
def ready(loc):
    installed(loc)
    release(loc, VERSION); release(loc, PREV)
    return loc


def test_the_plan_lists_the_projects_on_this_version_and_the_previous_release(ready):
    loc = ready
    release(loc, OLDER)
    a = project(loc, 'Alpha', hosts=('codex', 'claude-code'))
    project(loc, 'Beta', now=PREV, record=False)
    plan = rollback.plan(loc)
    assert plan['available'] and plan['to'] == PREV and plan['from'] == VERSION
    assert [(p['name'], p['hosts']) for p in plan['projects']] == [('Alpha', ['codex', 'claude-code'])]
    assert plan['unchanged'] == [{'name': 'Beta', 'path': str(loc.home / 'Beta'), 'why': f'already on {PREV}'}]
    assert plan['release'] == str(loc.data / 'releases' / PREV) and not plan['blocked']


@pytest.mark.parametrize('case,why', [
    ('fresh', f'it was set up with {VERSION}, so there is no earlier version to go back to'),
    ('older', f'it was updated from {OLDER}, not {PREV}'),
    ('unfinished', 'its update did not finish; run Install / update for it first'),
])
def test_a_project_that_cannot_go_back_stops_it_with_a_plain_reason(ready, case, why):
    loc = ready
    project(loc, 'Alpha')
    project(loc, 'Gamma', record=case != 'fresh', before=OLDER if case == 'older' else PREV,
            state='installing' if case == 'unfinished' else 'complete')
    plan = rollback.plan(loc)
    assert not plan['available'] and plan['blocked'] == [{'name': 'Gamma', 'path': str(loc.home / 'Gamma'), 'why': why}]
    assert plan['reason'] == f'Some projects cannot go back: Gamma: {why}.'


def test_without_an_earlier_release_or_install_nothing_is_offered(loc):
    assert rollback.plan(loc)['reason'] == 'Project Memory is not installed yet.'
    installed(loc); release(loc, VERSION)
    release(loc, PREV, complete=False)            # an unusable leftover folder
    assert rollback.plan(loc)['reason'] == 'No earlier version of Project Memory is kept on this computer.'
    installed(loc, PREV)
    assert rollback.plan(loc)['reason'] == f'This computer has Project Memory {PREV} installed, not {VERSION}.'


class Runner:
    """Plays UPGRADE.py --rollback and the earlier activator; records every command."""

    def __init__(self, loc, *, fail=None):
        self.loc, self.fail, self.calls = loc, fail, []

    def __call__(self, args, *, timeout=30, env=None, cwd=None, input=None):
        args = [str(a) for a in args]; self.calls.append(args)
        assert env['MEMORY_DIRECT_IO'] == '1'
        if args[1].endswith('UPGRADE.py'):
            if self.fail == 'upgrade':
                return SimpleNamespace(returncode=1, stdout='{"ok": false}', stderr='')
            engine_file(Path(args[3]) / 'project_memory/scripts/memory_v62.py', PREV)
            return SimpleNamespace(returncode=0, stderr='', stdout=json.dumps(
                {'state': 'complete', 'code_only_rollback': True, 'prior_memory_preserved': True}, indent=2))
        assert Path(args[1]).as_posix().endswith(f'releases/{PREV}/app/activate.py')   # Windows paths use \ (run 39)
        assert read_json(self.loc.state_file)['product_version'] == PREV   # the earlier activator's own check
        if self.fail == 'reconnect':
            return SimpleNamespace(returncode=1, stdout=json.dumps({'ok': False, 'message': 'Codex settings unreadable.'}), stderr='')
        state = 'installed' if '--apply' in args else 'already_current'
        return SimpleNamespace(returncode=0, stderr='', stdout=json.dumps({'ok': True, 'state': state}))


def test_going_back_puts_files_back_then_reconnects_the_earlier_way(ready):
    loc = ready
    a = project(loc, 'Alpha', hosts=('codex', 'claude-code'))
    b = project(loc, 'Beta')
    plan = rollback.plan(loc); runner = Runner(loc); seen = []
    result = rollback.Rollback(loc, lambda *e: seen.append(e), runner=runner, idle_probe=lambda p, h: []).apply(plan)
    assert result == {'to': PREV, 'projects': ['Alpha', 'Beta'], 'hosts': ['claude-code', 'codex']}
    upgrade = [c for c in runner.calls if c[1].endswith('UPGRADE.py')]
    assert [c[3] for c in upgrade] == [str(a), str(b)] and all(c[4:] == ['--apply', '--quiesced', '--rollback'] for c in upgrade)
    assert upgrade[0][0] == str(loc.interpreter)                     # this version's own rollback
    activations = [c for c in runner.calls if c[1].endswith('activate.py')]
    assert [(c[3], c[5], '--apply' in c) for c in activations] == [
        ('codex', str(a), True), ('codex', str(a), False), ('claude-code', str(a), True), ('claude-code', str(a), False),
        ('claude-code', str(b), True), ('claude-code', str(b), False)]
    assert activations[0][0] == str(rollback.release_python(loc.data / 'releases' / PREV, loc.system))
    assert runner.calls.index(upgrade[-1]) < runner.calls.index(activations[0])
    state = read_json(loc.state_file)
    assert state['product_version'] == PREV
    assert state['rollback']['state'] == 'complete' and state['rollback']['done'] == [str(a), str(b)]
    entry = state['projects'][str(a)]
    assert entry['engine_scripts']['memory_v62.py'] == hashlib.sha256(
        (a / 'project_memory/scripts/memory_v62.py').read_bytes()).hexdigest()
    assert seen[-1] == ('rollback', f'Back on {PREV}', 100)


def test_a_failed_project_stops_before_the_version_changes(ready):
    loc = ready
    project(loc, 'Alpha')
    with pytest.raises(SetupError) as error:
        rollback.Rollback(loc, runner=Runner(loc, fail='upgrade'), idle_probe=lambda p, h: []).apply(rollback.plan(loc))
    assert error.value.code == 'ROLLBACK_PROJECT' and 'copy made before the update are kept' in error.value.remedy
    assert read_json(loc.state_file)['product_version'] == VERSION


def test_a_failed_reconnect_names_the_next_step(ready):
    loc = ready
    project(loc, 'Alpha', hosts=('codex',))
    with pytest.raises(SetupError) as error:
        rollback.Rollback(loc, runner=Runner(loc, fail='reconnect'), idle_probe=lambda p, h: []).apply(rollback.plan(loc))
    assert error.value.code == 'ROLLBACK_RECONNECT' and 'Codex settings unreadable.' in str(error.value)
    assert error.value.remedy == f'Open Project Memory Setup {PREV} and choose Install / update for it.'


def test_a_change_after_the_review_is_refused(ready):
    loc = ready
    project(loc, 'Alpha'); reviewed = rollback.plan(loc)
    project(loc, 'Beta')
    runner = Runner(loc)
    with pytest.raises(SetupError) as error:
        rollback.Rollback(loc, runner=runner, idle_probe=lambda p, h: []).apply(reviewed)
    assert error.value.code == 'ROLLBACK_CHANGED' and runner.calls == []


def test_the_earlier_setup_is_found_by_its_version(tmp_path):
    # Each system's search, whichever system runs the test (Windows looks only for its installer: run 39).
    mac = SimpleNamespace(system='Darwin', home=tmp_path)
    downloads = tmp_path / 'Downloads' / 'Project Memory 6.7.1'
    for version, name in ((VERSION, 'Project Memory Setup.app'), (PREV, 'Project Memory Setup 2.app')):
        plist = downloads / name / 'Contents/Info.plist'; plist.parent.mkdir(parents=True)
        plist.write_bytes(plistlib.dumps({'CFBundleShortVersionString': version}))
    assert rollback.find_setup(mac, PREV, roots=[tmp_path]) == downloads / 'Project Memory Setup 2.app'
    assert rollback.find_setup(mac, OLDER, roots=[tmp_path]) is None
    windows = SimpleNamespace(system='Windows', home=tmp_path)
    exe = tmp_path / 'Downloads' / f'Project-Memory-{PREV}-Windows-Setup-candidate.exe'; exe.write_bytes(b'')
    assert rollback.find_setup(windows, PREV, roots=[tmp_path]) == exe


def test_the_window_goes_back_and_offers_the_earlier_setup(ready):
    from pmsetup.rollback_dialog import RollbackDialog
    app = QApplication.instance() or QApplication([])
    loc = ready
    project(loc, 'Alpha', hosts=('cowork',))
    opened = []

    class Service:
        def __init__(self, loc, emit, cancel):
            self.emit = emit

        def apply(self, reviewed):
            self.emit('rollback', 'Putting Alpha back', 10)
            return {'to': PREV, 'projects': ['Alpha'], 'hosts': ['cowork']}
    # The copy Setup finds there: the Mac app, or on Windows that version's installer (rollback.find_setup; run 39).
    found = (Path('/Applications/Project Memory Setup.app') if loc.system == 'Darwin'
             else loc.home / 'Downloads' / f'Project-Memory-{PREV}-Windows-Setup-candidate.exe')
    dialog = RollbackDialog(loc, service=Service, finder=lambda loc, v: found,
                            opener=lambda loc, path: opened.append(str(path)))
    assert dialog.go_button.isEnabled() and dialog.go_button.text() == f'Go back to {PREV}'
    dialog.go(); dialog.job.wait(5000); app.processEvents(); app.processEvents()
    assert dialog.go_button.objectName() == 'done' and dialog.go_button.text() == f'✓ Back on {PREV}'
    assert 'Last step: open Project Memory Setup' in dialog.status.text()
    assert dialog.open_button.isVisible() or not dialog.isVisible()
    dialog.open_previous()
    assert opened == [str(found)]
    blocked = RollbackDialog(loc, plan={'available': False, 'to': PREV, 'reason': 'No earlier version is kept.'})
    assert not blocked.go_button.isEnabled()
    dialog.close(); blocked.close(); app.processEvents()


def test_the_uninstall_page_offers_going_back(ready):
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    loc = ready
    project(loc, 'Alpha')
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)]); window.show(); app.processEvents()
    assert window.rollback_card.isHidden()
    window.choose_mode('uninstall'); app.processEvents()
    assert window.rollback_card.isVisible() and window.rollback_button.isEnabled()
    assert window.rollback_title.text() == f'Go back to Project Memory {PREV}'
    window.choose_mode('install'); app.processEvents()
    assert window.rollback_card.isHidden()
    window.close(); app.processEvents()
