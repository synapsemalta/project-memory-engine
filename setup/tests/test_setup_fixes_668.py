# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 Setup fixes (Mac first; Windows behaviour unchanged unless said).

F57: Diagnostics showed "Observed" when any hook note of an app was under a day old (any
     project, any event). Now one plain line per project from the dispatcher's outcome record,
     and "observed" only from hook calls that ended ok; an older dispatcher's note is the fallback.
F52: an older copy of Setup stopped with "does not match its release". It now says
     plainly that it is a different copy, names this copy and the installed one, and warns
     when two copies are open at once (a lock in Setup's data folder, stale-safe).
F53: an unanswered macOS folder-access prompt left Setup on "Preparing" for three hours.
     Setup asks on the first screen and says what it waits for.
F54: the search-model picker said 4B prepares 1,000 notes in about 1 minute; it took about 8.
F56: one Claude account on two computers: an upload replaces the plugin on both. The Mac
     plugin starts a stable launcher, and Setup says so before it makes or offers the file.
F58: Claude Code's connection was still "project-memory-621"; renamed, approvals carried over.
Wording: technical details toggle, What runs?, Allow result, Diagnostics agreeing with What's
     left, Save report in Downloads.

Fixtures use temporary folders only; no real project, home folder or app is touched.
"""
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import threading
import time
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pmsetup import APPLICATION_FILES, VERSION, claude_connection, cowork_plugin, finish_steps, folder_access
from pmsetup import hook_outcomes as outcomes, search_model as sm, setup_copy
from pmsetup.integrations import STATUSLINE_PENDING, hook_command, hook_program, install_integration, integration_current
from pmsetup.ownership import Ownership
from pmsetup.system import SetupError, digest, read_json, write_json


def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def wait(predicate, seconds=5):
    from PySide6.QtTest import QTest
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        app().processEvents(); QTest.qWait(10)
    assert predicate()


def window(loc, **kwargs):
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app()
    hosts = kwargs.pop('hosts', [Host('codex', 'Codex', True), Host('claude-code', 'Claude Code', True),
                                 Host('cowork', 'Claude Cowork', True)])
    return SetupWindow(loc, hosts=hosts, auto_hook_check=False, **kwargs)


def close(win):
    if win.project_job:
        win.project_job.wait(5000)
    win.close(); app().processEvents()


def outcome(data, host, key, status, *, ago=0, engine_code=None, elapsed_ms=None, event='UserPromptSubmit'):
    ring = outcomes.Ring(data, host, key, event)
    ring.entry['started_at'] = round(time.time() - ago, 3)
    ring.record(status=status, engine_code=engine_code, elapsed_ms=elapsed_ms)


# F57: Setup's diagnostics line per project

def test_the_line_says_how_the_last_messages_fared():
    import tempfile
    with tempfile.TemporaryDirectory() as raw:
        # the folder's real path: Setup writes nowhere through a link (on a Mac /var is one; 7.2.1 Mac checks)
        data = Path(raw).resolve(); key = outcomes.project_key('/fixture/Studio')
        for _ in range(17):
            outcome(data, 'codex', key, 'ok', ago=900, engine_code='prompt_recorded')
        outcome(data, 'codex', key, 'timeout', ago=600, elapsed_ms=16200)
        outcome(data, 'codex', key, 'ok', ago=400, engine_code='prompt_skipped_helper_chat')
        outcome(data, 'codex', key, 'ok', ago=180, engine_code='prompt_recorded')
        outcome(data, 'codex', key, 'ok', ago=100, engine_code='prompt_skipped_helper_chat')
        now = time.time()
        clock = outcomes.clock(outcomes.prompt_summary(data, 'codex', key, now=now)['last_failure']['started_at'], now)
        assert outcomes.prompt_line(data, 'codex', key, now=now, app='Codex') == (
            f'Last message recorded 3 min ago (17 of the last 20; 1 timed out at {clock} after 16 s; '
            '2 helper chats skipped)')
        assert outcomes.last_ok(data, 'codex', key, now=now) == pytest.approx(now - 100, abs=1)
        other = outcomes.project_key('/fixture/Other')
        for _ in range(2):
            outcome(data, 'codex', other, 'host_stopped')
        outcome(data, 'codex', other, 'running', ago=outcomes.STALE_AFTER_S + 5)
        now = time.time()
        line = outcomes.prompt_line(data, 'codex', other, now=now, app='Codex')
        assert line.startswith('No message recorded yet (0 of the last 3; 3 not recorded, the last was stopped by Codex at ')
        assert outcomes.last_ok(data, 'codex', other, now=now) is None, 'only ok calls count as observed'
        older = outcomes.project_key('/fixture/Older')     # the project's own helper predates 6.6.8
        # 7.4: 90 s back, not 60: "1 min ago" rounds down, and 60 s became 59 when the call ran a moment slow
        outcome(data, 'codex', older, 'ok', ago=150); outcome(data, 'codex', older, 'ok', ago=90)
        now = time.time()
        assert outcomes.prompt_line(data, 'codex', older, now=now).startswith(
            'Hooks ran for the last 2 messages, the last 1 min ago. This project\'s Project Memory is older')
        assert outcomes.prompt_line(data, 'codex', outcomes.project_key('/fixture/None'), now=now) is None


def diagnostics(loc, monkeypatch, state):
    import pmsetup.engine as module
    write_json(loc.state_file, state)
    monkeypatch.setattr(module, 'detect_hosts', lambda loc: [])
    monkeypatch.setattr('pmsetup.legacy.inspect_legacy', lambda loc, selected: [])
    return json.loads(module.Engine(loc).diagnostics(test_search=False))


def base_state(loc, projects, **integrations):
    return {'format': 2, 'product_version': VERSION, 'files': {}, 'hooks': {}, 'integrations': integrations,
            'projects': {str(path): {'hosts': hosts} for path, hosts in projects.items()}}


def test_diagnostics_show_one_line_per_project_and_observe_only_ok_calls(loc, monkeypatch):
    studio, quiet, legacy = loc.home / 'Studio', loc.home / 'Quiet', loc.home / 'Legacy'
    state = base_state(loc, {studio: ['codex'], quiet: ['codex'], legacy: ['codex']},
                       codex={'status': 'installed', 'hooks': 'awaiting_host_verification',
                              'next': "On What's left in Setup, click Allow Project Memory."})
    for _ in range(3):
        outcome(loc.data, 'codex', outcomes.project_key(str(studio)), 'ok', ago=200, engine_code='prompt_recorded')
    outcome(loc.data, 'codex', outcomes.project_key(str(quiet)), 'deferred')
    # A release whose dispatcher is older left only its latest-run note (hook-observations).
    write_json(loc.data / 'hook-observations/codex' / (outcomes.project_key(str(legacy)) + '.json'),
               {'host': 'codex', 'event': 'Stop', 'at': time.time() - 7200, 'outcome': 'ran', 'exit_code': 0})
    report = diagnostics(loc, monkeypatch, state)
    row = next(c for c in report['checks'] if c['component'] == 'Codex hooks')
    assert row['status'] == 'observed'
    lines = {item['project']: item['line'] for item in row['projects']}
    assert lines['Studio'] == 'Last message recorded 3 min ago (3 of the last 3)'
    assert lines['Quiet'] == 'No message recorded yet (0 of the last 1)'
    assert lines['Legacy'].startswith('Hooks last ran 2 hours ago. The hook program that ran is older')
    # Deferred or refused calls alone are never "observed".
    for path in (loc.data / 'hook-outcomes/codex' / outcomes.project_key(str(studio))).glob('*.json'):
        path.unlink()
    (loc.data / 'hook-observations/codex' / (outcomes.project_key(str(legacy)) + '.json')).unlink()
    report = diagnostics(loc, monkeypatch, state)
    row = next(c for c in report['checks'] if c['component'] == 'Codex hooks')
    assert row['status'] == 'awaiting_host_verification'
    assert {item['project']: item['line'] for item in row['projects']}['Studio'] == (
        'No hook run seen yet. Start a new chat in this project.')


def test_the_diagnostics_window_shows_the_project_lines(loc):
    win = window(loc)
    report = {'checks': [{'component': 'Codex hooks', 'status': 'observed', 'detail': 'Hooks ran in the last day.',
                          'projects': [{'project': 'Studio', 'line': 'Last message recorded 3 min ago (3 of the last 3)'}]}]}
    win.display_diagnostics(json.dumps(report))
    assert 'Codex hooks: Observed\nHooks ran in the last day.\nStudio: Last message recorded 3 min ago (3 of the last 3)' in (
        win.diagnostic_text.toPlainText())
    close(win)


# F52: a different copy of Setup, and two copies at once

def fixture_release(loc, monkeypatch):
    import pmsetup.engine as module
    bundle = loc.home / 'fixture-setup-bundle'; bundle.mkdir()
    shutil.copytree(ROOT / 'pmsetup', bundle / 'pmsetup', ignore=shutil.ignore_patterns('__pycache__'))
    for name in APPLICATION_FILES:
        (bundle / name).parent.mkdir(parents=True, exist_ok=True); shutil.copy2(ROOT / name, bundle / name)
    binary = bundle / 'runtime/python' / ('python.exe' if loc.system == 'Windows' else 'bin/python3')
    binary.parent.mkdir(parents=True); binary.write_text('fixture runtime is never executed')
    archive = bundle / 'payloads/fixture.zip'; archive.parent.mkdir()
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('engine/VERIFY-PACKAGE.py', '# fixture verifier never executed\n')
    monkeypatch.setattr(loc, 'bundle', bundle)
    engine = module.Engine(loc)
    monkeypatch.setattr(engine, 'manifest', lambda: {'payloads': {loc.platform_key: {
        'file': archive.name, 'sha256': digest(archive), 'root': 'engine'}}})
    monkeypatch.setattr(module, 'run', lambda argv, **kw: subprocess.CompletedProcess(argv, 0, '', ''))
    engine.prepare_release()
    return engine, bundle, archive


def test_an_older_copy_of_the_same_version_says_so_plainly_and_changes_nothing(loc, monkeypatch):
    engine, bundle, archive = fixture_release(loc, monkeypatch)
    assert not setup_copy.differs_from_installed(loc)
    engine.state['setup_copy'] = {'version': VERSION, 'build': '', 'path': '/Applications/Project Memory Setup.app',
                                  'at': 1792540800}
    (bundle / 'pmsetup/gui.py').write_text((bundle / 'pmsetup/gui.py').read_text(encoding='utf-8') + '\n# an older copy\n',
                                           encoding='utf-8')
    before = {p: p.read_bytes() for p in (loc.release / 'app').rglob('*') if p.is_file()}
    with pytest.raises(SetupError) as error:
        engine.prepare_release()
    assert error.value.code == 'OTHER_SETUP_COPY'
    assert str(error.value) == (f'This is a different copy of Project Memory Setup than the one that installed Project '
                                f'Memory {VERSION} on this computer, probably an older one. Nothing was changed.')
    assert f'This copy: Project Memory Setup {VERSION} at {bundle}.' in error.value.remedy
    assert (f'On this computer: Project Memory {VERSION}, installed by Project Memory Setup {VERSION} at '
            '/Applications/Project Memory Setup.app on ') in error.value.remedy
    assert 'does not match its release' not in str(error.value) + error.value.remedy
    assert before == {p: p.read_bytes() for p in (loc.release / 'app').rglob('*') if p.is_file()}
    assert setup_copy.differs_from_installed(loc)
    # An earlier build with another engine package names both copies too (6.6.6 W16 wording kept).
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('engine/VERIFY-PACKAGE.py', '# another build\n')
    with pytest.raises(SetupError) as error:
        engine.prepare_release()
    assert error.value.code == 'RELEASE_CONFLICT' and 'This copy: Project Memory Setup' in error.value.remedy


def test_install_records_the_copy_that_installed_the_release(loc, monkeypatch):
    state = {}
    setup_copy.record_installer(loc, state)
    assert state['setup_copy']['path'] == str(loc.bundle) and state['setup_copy']['version'] == VERSION
    assert setup_copy.installed_by(state)['path'] == str(loc.bundle)
    assert '(the copy of Setup that installed it was not recorded)' in setup_copy.installed_text(loc, {})
    source = (ROOT / 'pmsetup/engine.py').read_text(encoding='utf-8')
    assert source.index('package = self.prepare_release()') < source.index('record_installer(self.loc, self.state)')


LOCK_HOLDER = ("import sys;sys.path.insert(0,sys.argv[1]);from pathlib import Path;from pmsetup.system import Locations;"
               "from pmsetup.setup_copy import WindowLock;loc=Locations('Darwin',Path(sys.argv[2]),Path(sys.argv[3]),"
               "Path(sys.argv[4]));lock=WindowLock(loc);import os;print(lock.claim(),os.getpid(),flush=True);sys.stdin.read()")


def test_a_second_open_copy_is_warned_about_and_a_closed_one_leaves_no_warning(loc):
    other = loc.home / 'Other Copy.app'
    child = subprocess.Popen([sys.executable, '-B', '-c', LOCK_HOLDER, str(ROOT), str(loc.home), str(loc.data), str(other)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        claimed, pid = child.stdout.readline().split()
        assert claimed == 'None'          # the first copy holds the lock
        # Its own process ID: on Windows a venv's python.exe starts the real interpreter as a child.
        pid = int(pid)
        found = setup_copy.WindowLock(loc).claim()
        assert found == {'version': VERSION, 'build': '', 'path': str(other), 'pid': pid}
        win = window(loc)
        assert not win.copy_warning.isHidden()
        assert win.copy_warning.text() == (
            f'Another copy is open: Project Memory Setup {VERSION} at {other} (process {pid}). Close one of them '
            "so they do not get in each other's way; Setup lets only one of them make changes at a time.")
        close(win)
    finally:
        child.stdin.close(); child.wait(10)
    # The system dropped the lock when that copy ended: no stale warning.
    lock = setup_copy.WindowLock(loc)
    assert lock.claim() is None
    record = json.loads((loc.data / setup_copy.INFO_NAME).read_text())
    assert record['pid'] == os.getpid() and record['version'] == VERSION
    lock.release()


def test_details_left_by_an_ended_copy_are_never_shown_as_an_open_one(loc):
    dead = subprocess.Popen([sys.executable, '-c', 'pass']); dead.wait()
    loc.data.mkdir(parents=True)
    (loc.data / setup_copy.INFO_NAME).write_text(json.dumps({'version': '6.6.7', 'path': '/old/copy', 'pid': dead.pid}))
    assert setup_copy.WindowLock(loc).other() == {}
    assert setup_copy.other_copy_warning({}).startswith('Another copy is open: Project Memory Setup. Close one')
    assert setup_copy.other_copy_warning(None) is None


def test_the_first_screen_warns_when_this_copy_is_not_the_installed_one(loc, monkeypatch):
    monkeypatch.setattr(setup_copy, 'differs_from_installed', lambda loc: True)
    win = window(loc)
    assert not win.copy_warning.isHidden()
    assert win.copy_warning.text().startswith(f'This copy of Project Memory Setup is not the one that installed Project '
                                              f'Memory {VERSION} here; it is probably an older one')
    assert f'This copy: {loc.bundle}.' in win.copy_warning.text()
    assert 'This copy: ' + str(loc.bundle) == win.footer.toolTip()
    close(win)
    assert setup_copy.WindowLock(loc).claim() is None, 'closing the window let go of the lock'


def test_the_report_names_the_copy_that_runs(loc, monkeypatch):
    report = diagnostics(loc, monkeypatch, base_state(loc, {}))
    row = next(c for c in report['checks'] if c['component'] == 'Setup application')
    assert row['location'] == str(loc.bundle).replace(str(loc.home), '<HOME>') or row['location'] == str(loc.bundle)


# F53: macOS folder access, asked on the first screen

def test_asking_says_what_setup_waits_for_and_reports_each_answer(loc):
    desktop, documents = loc.home / 'Desktop/Studio', loc.home / 'Documents/Notes'
    gate = threading.Event(); said = []

    def emit(*args):
        said.append(args); gate.set()      # the person answers once Setup has said what it waits for

    def probe(path):
        if 'Desktop' in path:
            assert gate.wait(10)
        if 'Documents' in path:
            raise PermissionError(1, 'Operation not permitted')
    answers = folder_access.ask([str(desktop), str(loc.home / 'Code/x'), str(documents), str(loc.home / 'Desktop/Two')],
                                loc.home, emit=emit, probe=probe, patience=1.0, poll=0.02, after='Finding your projects…')
    assert answers == {'Desktop': 'allowed', 'Documents': 'denied'}
    assert said == [('access', 'macOS is asking whether Project Memory Setup may use your Desktop folder; answer the '
                               'prompt to continue. If you cannot see it, it may be behind this window.', None),
                    ('access', 'Finding your projects…', None)]
    assert folder_access.needed([str(loc.home / 'Library/x'), '/Volumes/Disk/p'], loc.home) == {}


def test_waiting_for_an_answer_can_be_paused(loc):
    cancel = threading.Event(); release = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    from pmsetup.system import Cancelled
    with pytest.raises(Cancelled):
        folder_access.ask([str(loc.home / 'Downloads/p')], loc.home, probe=lambda path: release.wait(5),
                          cancel=cancel, patience=0.05, poll=0.02)
    release.set()


def test_the_first_screen_asks_before_any_project_folder_is_opened(loc, monkeypatch):
    loc.system = 'Darwin'      # the Mac behaviour, also when these tests run on Windows
    project = loc.home / 'Desktop/Studio'; project.mkdir(parents=True)
    write_json(loc.state_file, base_state(loc, {project: ['codex']}))
    import pmsetup.projects as projects
    order = []; gate = threading.Event()
    real = projects.inspect_project
    monkeypatch.setattr(projects, 'inspect_project', lambda *a, **k: (order.append('inspect'), real(*a, **k))[1])

    def probe(path):
        order.append('probe'); gate.wait(10)
    win = window(loc, folder_probe=probe)
    wait(lambda: win.discovery_note.text().startswith('macOS is asking whether Project Memory Setup may use your '
                                                      'Desktop folder'))
    assert order == ['probe'] and not win.next_button.isEnabled()
    gate.set()
    wait(lambda: not win.project_job.isRunning())
    app().processEvents()
    assert order == ['probe', 'inspect'] and win.discovery_note.text().startswith('1 project found')
    close(win)


def test_a_denied_folder_is_named_with_its_fix_on_the_first_screen_and_at_install(loc):
    loc.system = 'Darwin'
    project = loc.home / 'Documents/Notes'; project.mkdir(parents=True)
    write_json(loc.state_file, base_state(loc, {project: ['codex']}))

    def denied(path):
        raise PermissionError(1, 'Operation not permitted')
    win = window(loc, folder_probe=denied)
    wait(lambda: not win.project_job.isRunning()); app().processEvents()
    assert 'macOS does not let Project Memory Setup use your Documents folder' in win.discovery_note.text()
    assert 'Privacy & Security' in win.discovery_note.text() and 'Refresh list' in win.discovery_note.text()
    from pmsetup.projects import inspect_project
    win.selected = ['codex']; win.selected_projects = [inspect_project(project)]; win.semantic.setChecked(False)
    win.start_install(); win.job.wait(10000); app().processEvents()
    assert win.stage_name.text() == 'Setup needs your attention'
    assert 'FOLDER_ACCESS' in win.activity.toPlainText()
    assert 'turn on Documents Folder for Project Memory Setup' in win.activity.toPlainText()
    assert not loc.release.exists(), 'nothing was installed'
    close(win)


def test_other_systems_never_ask(loc, monkeypatch):
    loc.system = 'Darwin'
    win = window(loc, folder_probe=lambda path: pytest.fail('no folder prompt outside macOS'))
    wait(lambda: not win.project_job.isRunning())
    monkeypatch.setattr(win.loc, 'system', 'Windows')
    assert win.ask_folder_access([str(loc.home / 'Desktop/x')], lambda *a: None, threading.Event(), 'x') == {}
    close(win)


# F54: honest note preparation times

def test_note_preparation_times_are_measured_or_said_to_be_estimates():
    computer = {'memory_gb': 16, 'chip': 'Apple M1 Pro'}
    four = sm.describe('qwen3-embedding:4b', computer)
    assert four[2].endswith('Preparing notes takes about 8 minutes per 1,000 notes (measured on an M1 Pro Mac with '
                            '16 GB, Oct 2026).')
    assert sm.describe('qwen3-embedding:0.6b', computer)[1].endswith(
        'Preparing notes takes about 80 seconds per 1,000 notes (measured on an M1 Pro Mac with 16 GB, Oct 2026).')
    assert sm.describe('qwen3-embedding:8b', computer)[1].endswith('about 16 minutes per 1,000 notes (an estimate).')
    measured = sm.describe('qwen3-embedding:4b', computer, {'query_seconds': 0.14, 'cold_seconds': 1.2,
                                                            'seconds_per_note': 0.06})
    assert measured[3] == 'On this computer: a search takes 0.14 s, the first one after a pause 1.2 s.'
    text = '\n'.join(measured)
    assert 'about 1 minute' not in text and '1 minutes' not in text


def test_the_review_page_gives_the_same_time(loc):
    from pmsetup.projects import inspect_project
    win = window(loc)
    wait(lambda: not win.project_job.isRunning())
    root = loc.home / 'Studio'; root.mkdir()
    win.projects_discovered(([inspect_project(root)], []))
    from PySide6.QtCore import Qt
    win.projects_table.topLevelItem(0).setCheckState(0, Qt.Checked)
    win.model_choice = 'qwen3-embedding:4b'; win.semantic.setChecked(True)
    win.review()
    assert ('With this model that takes about 8 minutes per 1,000 notes (measured on an M1 Pro Mac with 16 GB, '
            'Oct 2026)') in win.summary.text()
    assert 'This can take a few minutes' not in win.summary.text()
    close(win)


# F56: the Cowork plugin on a Mac, and the account-wide upload

def plugin_servers(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return json.loads(archive.read('.mcp.json'))['mcpServers'], archive.read('README.md').decode()


@pytest.mark.skipif(os.name == 'nt', reason='the launcher is a Mac (POSIX) script')
def test_the_mac_plugin_starts_a_stable_launcher_that_follows_updates(loc, monkeypatch):
    import pmsetup.system as system
    loc.system = 'Darwin'
    state = {}; owner = Ownership(loc.data, state)
    first = install_integration(loc, 'cowork', owner)
    servers, readme = plugin_servers(Path(first['plugin']).read_bytes())
    launcher = loc.data / 'bin/project-memory-python.sh'
    assert {entry['command'] for entry in servers.values()} == {str(launcher)}
    assert '/releases/' not in json.dumps(servers)
    assert 'replaces the Project Memory plugin on every computer that uses the same Claude account' in readme
    assert launcher.read_text().endswith(f'exec {shlex.quote(str(loc.interpreter))} "$@"\n') and os.access(launcher, os.X_OK)
    state['integrations']['cowork'] = first
    assert integration_current(loc, 'cowork', state)
    # The next version's Install / update points the same launcher at its own release.
    monkeypatch.setattr(system, 'VERSION', '9.9.9')
    assert '9.9.9' in str(loc.interpreter)
    assert not integration_current(loc, 'cowork', state)
    second = install_integration(loc, 'cowork', owner)
    assert plugin_servers(Path(second['plugin']).read_bytes())[0] == servers      # the plugin's launch line is stable
    assert launcher.read_text().endswith(f'exec {shlex.quote(str(loc.interpreter))} "$@"\n')
    # It really starts the Python it names.
    monkeypatch.setattr(type(loc), 'interpreter', property(lambda self: Path(sys.executable)))
    owner.put(launcher, cowork_plugin.launcher_script(loc), 'cowork', executable=True)
    ran = subprocess.run([str(launcher), '-c', 'import sys;print(sys.executable)'], capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0 and ran.stdout.strip() == sys.executable
    launcher.unlink()
    assert not integration_current(loc, 'cowork', state), 'a missing launcher is reinstalled'
    install_integration(loc, 'cowork', owner)
    assert launcher.is_file() and integration_current(loc, 'cowork', state)
    owner.remove('cowork')
    assert not launcher.exists() and not Path(second['plugin']).exists()


def test_windows_keeps_the_release_python(loc):
    loc.system = 'Windows'
    servers, _ = plugin_servers(cowork_plugin.package(loc))
    assert {entry['command'] for entry in servers.values()} == {str(loc.interpreter)}
    state = {}; install_integration(loc, 'cowork', Ownership(loc.data, state))
    assert not (loc.data / 'bin').exists()


def test_setup_says_an_upload_replaces_the_plugin_everywhere_before_making_and_offering_it(loc):
    zip_path = loc.data / finish_steps.PLUGIN_ZIP; zip_path.parent.mkdir(parents=True); zip_path.write_bytes(b'zip')
    offered = finish_steps.plugin_status(loc, {'changes_summary': {'integrations_updated': ['cowork']}})
    assert offered['state'] == 'todo' and offered['detail'].endswith(
        'Uploading it replaces the Project Memory plugin on every computer that uses the same Claude account.')
    win = window(loc)
    wait(lambda: not win.project_job.isRunning())
    win.review()
    assert ('Claude Cowork: Setup makes a new plugin file for you to upload in Claude. Uploading it replaces the '
            'Project Memory plugin on every computer that uses the same Claude account.') in win.summary.text()
    win.checkboxes['cowork'].setChecked(False); win.review()
    assert 'same Claude account' not in win.summary.text()
    close(win)


# F58: Claude Code's connection is "project-memory"; approvals follow it

def old_project(loc, name='Studio', *, command=None, servers=None):
    project = (loc.home / name).resolve(); project.mkdir(parents=True, exist_ok=True)
    entry = {'type': 'stdio', 'command': command or str(loc.interpreter), 'args': claude_connection.server_args(project),
             'env': {'MEMORY_DIRECT_IO': '1', 'MY_SETTING': 'keep'}}
    doc = {'mcpServers': {'mine': {'command': 'keep-me'}, 'project-memory-621': entry, **(servers or {})}, 'note': 7}
    (project / '.mcp.json').write_text(json.dumps(doc, indent=3))
    return project, entry


def test_an_update_renames_setups_own_entry_and_nothing_else(loc):
    project, entry = old_project(loc)
    plan = claude_connection.prepare(project, loc.interpreter, home=loc.home)
    assert plan.action == 'rename' and plan.public()['name'] == 'project-memory'
    assert plan.public()['renamed_from'] == 'project-memory-621'
    plan.apply()
    doc = json.loads((project / '.mcp.json').read_text())
    assert list(doc['mcpServers']) == ['mine', 'project-memory'] and doc['mcpServers']['project-memory'] == entry
    assert doc['note'] == 7 and doc['mcpServers']['mine'] == {'command': 'keep-me'}
    assert claude_connection.prepare(project, loc.interpreter, home=loc.home).action == 'preserve'
    # An older release's private Python moves to this one in the same step (as in 6.6.1).
    older = loc.data / 'releases/6.5.0' / loc.interpreter.relative_to(loc.release)   # bin/python3 or python.exe
    project2, _ = old_project(loc, 'Older', command=str(older))
    plan = claude_connection.prepare(project2, loc.interpreter, home=loc.home)
    assert plan.action == 'rename_update_runtime' and plan.runtime == str(loc.interpreter)


def test_a_name_someone_else_uses_or_shadows_keeps_the_old_name(loc):
    project, _ = old_project(loc, servers={'project-memory': {'command': 'their-server'}})
    plan = claude_connection.prepare(project, loc.interpreter, home=loc.home)
    assert (plan.action, plan.name) == ('preserve', 'project-memory-621')
    shadow, _ = old_project(loc, 'Shadow')
    write_json(loc.home / '.claude.json', {'projects': {str(shadow): {'mcpServers': {'project-memory': {'command': 'x'}}}}})
    assert claude_connection.prepare(shadow, loc.interpreter, home=loc.home).name == 'project-memory-621'
    (loc.home / '.claude.json').write_text('{not json')
    assert claude_connection.prepare(shadow, loc.interpreter, home=loc.home).name == 'project-memory-621', \
        'when Claude Code\'s own file cannot be read, nothing is renamed'
    fresh = loc.home / 'Fresh'; fresh.mkdir()
    (loc.home / '.claude.json').unlink()
    assert claude_connection.prepare(fresh, loc.interpreter, home=loc.home).name == 'project-memory'
    # The plain name holding another project's server (a copied .mcp.json) is reviewed first, as before.
    copied = loc.home / 'Copied'; copied.mkdir()
    (copied / '.mcp.json').write_text(json.dumps({'mcpServers': {'project-memory': {
        'command': str(loc.interpreter), 'args': claude_connection.server_args(project), 'env': {'MEMORY_DIRECT_IO': '1'}}}}))
    before = (copied / '.mcp.json').read_bytes()
    with pytest.raises(SetupError) as error:
        claude_connection.prepare(copied, loc.interpreter, home=loc.home)
    assert error.value.code == 'MCP_CONFLICT' and (copied / '.mcp.json').read_bytes() == before


def test_a_working_old_name_is_current_and_waits_for_the_next_update():
    source = (ROOT / 'activate.py').read_text(encoding='utf-8')
    assert "connection.action in ('preserve','rename')" in source
    assert 'carry_approvals(project,loc.home,data=loc.data)' in source


def test_approvals_follow_the_new_name_without_touching_the_persons_own(loc):
    project, _ = old_project(loc)
    claude_connection.prepare(project, loc.interpreter, home=loc.home).apply()
    local = project / '.claude/settings.local.json'
    write_json(local, {'permissions': {'allow': ['Bash(npm test)', 'mcp__project-memory-621__memory_search_saved',
                                                 'mcp__project-memory-6210__other'],
                                       'deny': ['mcp__project-memory-621__memory_checkpoint_task']},
                       'enabledMcpjsonServers': ['project-memory-621'], 'spinnerTipsEnabled': False})
    if os.name == 'posix': os.chmod(local, 0o644)
    shared = project / '.claude/settings.json'
    write_json(shared, {'permissions': {'ask': ['mcp__project-memory-621']}})
    user = loc.home / '.claude/settings.json'
    write_json(user, {'permissions': {'allow': ['mcp__project-memory-621__*']}, 'statusLine': {'command': 'x'}})
    results = claude_connection.carry_approvals(project, loc.home, data=loc.data)
    assert [(Path(r['path']), r['state']) for r in results] == [(local, 'carried'), (shared, 'carried'), (user, 'carried')]
    assert read_json(local) == {'permissions': {'allow': ['Bash(npm test)', 'mcp__project-memory-621__memory_search_saved',
                                                          'mcp__project-memory__memory_search_saved',
                                                          'mcp__project-memory-6210__other'],
                                                'deny': ['mcp__project-memory-621__memory_checkpoint_task',
                                                         'mcp__project-memory__memory_checkpoint_task']},
                                'enabledMcpjsonServers': ['project-memory-621', 'project-memory'],
                                'spinnerTipsEnabled': False}
    assert read_json(shared) == {'permissions': {'ask': ['mcp__project-memory-621', 'mcp__project-memory']}}
    assert read_json(user) == {'permissions': {'allow': ['mcp__project-memory-621__*', 'mcp__project-memory__*']},
                               'statusLine': {'command': 'x'}}
    if os.name == 'posix': assert local.stat().st_mode & 0o777 == 0o644
    backups = sorted((loc.data / 'backups/claude-approvals').rglob('*.json'))
    assert len(backups) == 3
    stamp = {p: p.read_bytes() for p in (local, shared, user)}
    assert claude_connection.carry_approvals(project, loc.home, data=loc.data) == []      # nothing asks twice
    assert stamp == {p: p.read_bytes() for p in (local, shared, user)}


def test_choices_an_older_claude_code_kept_in_its_own_file_move_to_local_settings(loc):
    project, _ = old_project(loc)
    claude_connection.prepare(project, loc.interpreter, home=loc.home).apply()
    claude_state = {'projects': {str(project): {'enabledMcpjsonServers': ['project-memory-621'], 'history': ['x']}}}
    write_json(loc.home / '.claude.json', claude_state)
    before = (loc.home / '.claude.json').read_bytes()
    results = claude_connection.carry_approvals(project, loc.home)
    assert results == [{'path': str(project / '.claude/settings.local.json'), 'state': 'carried',
                        'added': ['enabledMcpjsonServers: project-memory']}]
    assert read_json(project / '.claude/settings.local.json') == {'enabledMcpjsonServers': ['project-memory']}
    assert (loc.home / '.claude.json').read_bytes() == before, 'Claude Code\'s own file is never written'


def test_nothing_is_carried_while_the_project_keeps_the_old_name(loc):
    project, _ = old_project(loc, servers={'project-memory': {'command': 'their-server'}})
    write_json(project / '.claude/settings.local.json', {'permissions': {'allow': ['mcp__project-memory-621__x']}})
    assert claude_connection.carry_approvals(project, loc.home) == []
    assert read_json(project / '.claude/settings.local.json') == {'permissions': {'allow': ['mcp__project-memory-621__x']}}


def test_a_repository_root_and_odd_files_are_handled_safely(loc):
    repository = loc.home / 'Repo'; (repository / '.git').mkdir(parents=True)
    project, _ = old_project(loc, 'Repo/app')
    claude_connection.prepare(project, loc.interpreter, home=loc.home).apply()
    root_local = repository / '.claude/settings.local.json'
    write_json(root_local, {'permissions': {'allow': ['mcp__project-memory-621__memory_discover']}})
    broken = project / '.claude/settings.json'; broken.parent.mkdir(parents=True); broken.write_text('{"a":1,"a":2}')
    results = claude_connection.carry_approvals(project, loc.home)
    assert {Path(r['path']): r['state'] for r in results} == {broken: 'not_changed', root_local: 'carried'}
    assert broken.read_text() == '{"a":1,"a":2}'
    assert 'mcp__project-memory__memory_discover' in read_json(root_local)['permissions']['allow']


def test_removing_claude_code_finds_the_connection_under_either_name(loc):
    from pmsetup.project_links import remember_project, remove_project_links
    project, entry = old_project(loc)
    state = {}; remember_project(state, project, 'claude-code')
    assert state['projects'][str(project)]['claude_mcp_name'] == 'project-memory-621'
    claude_connection.prepare(project, loc.interpreter, home=loc.home).apply()
    remember_project(state, project, 'claude-code')
    assert state['projects'][str(project)]['claude_mcp_name'] == 'project-memory'
    assert remove_project_links(state, ['claude-code']) == []
    assert json.loads((project / '.mcp.json').read_text())['mcpServers'] == {'mine': {'command': 'keep-me'}}


def test_a_real_update_renames_and_carries_approvals(package, tmp_path, private_python):
    root = tmp_path.resolve(); home = root / 'home'; data = home / 'setup-data'; project = root / 'Studio'
    home.mkdir(); project.mkdir()
    code = ("import sys,json;sys.path.insert(0,sys.argv[1]);from pathlib import Path;from pmsetup.system import Locations;"
            "import activate;loc=Locations('Windows' if sys.platform=='win32' else 'Darwin',Path(sys.argv[2]),"
            "Path(sys.argv[3]),Path(sys.argv[1]));print(json.dumps(activate.activate_selected_project(loc,"
            "Path(sys.argv[4]),Path(sys.argv[5]),Path(sys.argv[6]),'claude-code',apply=True,quiesced=True)))")

    def activate():
        result = subprocess.run([str(private_python), '-c', code, str(ROOT), str(home), str(data), str(package),
                                 str(project), str(private_python)], cwd=ROOT, capture_output=True, text=True,
                                timeout=600, env=dict(os.environ, MEMORY_DIRECT_IO='1', PYTHONDONTWRITEBYTECODE='1'))
        assert result.returncode == 0, result.stderr[-3000:]
        return json.loads(result.stdout.splitlines()[-1])
    first = activate()
    assert first['claude_connection']['name'] == 'project-memory' and first['claude_connection']['action'] == 'create'
    # Make it a 6.6.7 project: the old name, approvals for it, and older helpers to update.
    doc = json.loads((project / '.mcp.json').read_text())
    doc['mcpServers'] = {'project-memory-621': doc['mcpServers']['project-memory']}
    (project / '.mcp.json').write_text(json.dumps(doc, indent=2))
    write_json(project / '.claude/settings.local.json', {'enabledMcpjsonServers': ['project-memory-621'],
               'permissions': {'allow': ['mcp__project-memory-621__memory_search_saved']}})
    write_json(home / '.claude/settings.json', {'permissions': {'allow': ['mcp__project-memory-621__*']}})
    helper = project / 'project_memory/scripts/memory_v62.py'
    helper.write_bytes(helper.read_bytes() + b'\n# older source fixture\n')
    second = activate()
    assert second['claude_connection']['action'] == 'rename'
    assert second['claude_connection']['renamed_from'] == 'project-memory-621'
    assert list(json.loads((project / '.mcp.json').read_text())['mcpServers']) == ['project-memory']
    assert 'mcp__project-memory__memory_search_saved' in read_json(project / '.claude/settings.local.json')['permissions']['allow']
    assert read_json(project / '.claude/settings.local.json')['enabledMcpjsonServers'] == ['project-memory-621', 'project-memory']
    assert read_json(home / '.claude/settings.json')['permissions']['allow'] == ['mcp__project-memory-621__*', 'mcp__project-memory__*']
    assert second['global_settings_changed'] is True and len(second['claude_approvals']) == 2
    state = read_json(data / 'installation.json')
    assert state['projects'][str(project)]['claude_mcp_name'] == 'project-memory'


# Wording

def test_technical_details_says_hide_once_shown(loc):
    win = window(loc)
    assert win.details_button.text() == 'Show technical details' and win.activity.isHidden()
    win.details_button.click()
    assert win.details_button.text() == 'Hide technical details' and not win.activity.isHidden()
    win.details_button.click()
    assert win.details_button.text() == 'Show technical details' and win.activity.isHidden()
    close(win)


def test_what_runs_lists_events_and_the_program_with_commands_behind_details(loc, monkeypatch):
    from PySide6.QtWidgets import QDialog
    program = loc.data / 'releases/6.6.8/app/hook.py'; python = loc.data / 'releases/6.6.8/python/bin/python3'
    command = hook_command([python, program, '--host', 'codex'], loc.system)
    hooks = [{'eventName': name, 'sourcePath': str(loc.home / '.codex/hooks.json'), 'command': command}
             for name in ('sessionStart', 'userPromptSubmit', 'stop')]
    win = window(loc)
    win.hook_review = {'status': 'review_required', 'hooks': hooks}
    monkeypatch.setattr(QDialog, 'exec', lambda self: 0)
    win.show_inline_hook_details()
    dialog = win.hook_details_dialog
    assert dialog.summary.text() == '\n'.join([
        'Codex runs this Project Memory program at these moments:', str(program), '',
        '• When a chat starts', '• When you send a message', '• When Codex finishes a reply', '',
        'It runs with Project Memory’s own Python: ' + str(python), 'Set in: ' + str(loc.home / '.codex/hooks.json')])
    assert command not in dialog.summary.text() and dialog.technical.isHidden()
    dialog.toggle.click()
    assert not dialog.technical.isHidden() and command in dialog.technical.toPlainText()
    assert dialog.toggle.text() == 'Hide technical details'
    windows = hook_command([r'C:\Users\Ann\AppData\Local\Project Memory\python.exe',
                            r'C:\Users\Ann\AppData\Local\Project Memory\releases\6.6.8\app\hook.py', '--host', 'codex'],
                           'Windows')
    assert hook_program(windows) == (r'C:\Users\Ann\AppData\Local\Project Memory\releases\6.6.8\app\hook.py',
                                     r'C:\Users\Ann\AppData\Local\Project Memory\python.exe')
    assert hook_program('some other command') is None
    close(win)


def test_allow_says_what_was_done(loc):
    class Service:
        def __init__(self, *args, **kwargs): pass
        def inspect(self): return {'status': 'review_required', 'hooks': [{'eventName': 'stop'}], 'project_reviews': []}
        def allow(self, review): return {'status': 'trusted', 'hooks': [{'eventName': 'stop'}], 'project_reviews': []}
    win = window(loc, hook_service_factory=Service)
    wait(lambda: not win.project_job.isRunning())
    win.selected = ['codex']; win.pages.setCurrentIndex(3)
    win.check_inline_hooks(); win.hook_job.wait(3000); app().processEvents()
    win.allow_inline_hooks(); win.hook_job.wait(3000); app().processEvents()
    assert win.step_hooks.detail.text() == ('Done: Codex now allows Project Memory’s automatic checks (1). Start a new '
                                            'Codex chat in your project to use them.')
    assert 'Nothing to do here' not in win.step_hooks.detail.text() and win.step_hooks.state == 'done'
    close(win)


def test_diagnostics_agree_with_whats_left(loc, monkeypatch):
    studio = loc.home / 'Studio'
    claude = {'status': 'installed', 'hooks': 'awaiting_host_verification',
              'next': 'Open or restart Claude Code in your project.' + STATUSLINE_PENDING,
              'status_line': {'status': 'awaiting_host_verification'}}
    codex = {'status': 'installed', 'hooks': 'awaiting_host_verification', 'next': "On What's left, click Allow.",
             'hook_trust': {'status': 'trusted'}}
    state = base_state(loc, {studio: ['codex', 'claude-code']}, codex=codex, **{'claude-code': claude})
    report = diagnostics(loc, monkeypatch, state)
    rows = {c['component']: c for c in report['checks']}
    # The status line was applied: What's left no longer lists it, so Diagnostics does not either.
    assert not finish_steps.statusline_review_pending(state)
    assert rows['Claude Code hooks']['detail'] == 'Open or restart Claude Code in your project.'
    assert rows['Codex hooks']['detail'].startswith('Codex allows Project Memory’s hooks')
    # Projects Setup set up need no activation prompt, in both places.
    assert rows['Project activation']['status'] == 'set_up_by_setup'
    assert 'no activation prompt is needed' in rows['Project activation']['detail']
    win = window(loc); win.selected = ['codex', 'claude-code']
    win.refresh_chats([{'project': str(studio), 'state': 'installed'}])
    assert 'no activation prompt is needed' in win.step_chats.detail.text()
    close(win)
    claude['status_line'] = {'status': 'awaiting_settings_review'}
    report = diagnostics(loc, monkeypatch, base_state(loc, {}, **{'claude-code': claude}))
    rows = {c['component']: c for c in report['checks']}
    assert rows['Claude Code hooks']['detail'].endswith(STATUSLINE_PENDING.strip())
    assert rows['Project activation']['status'] == 'per_project_check_required'
    # Cowork has no hooks: its row follows the plugin step of What's left.
    zip_path = loc.data / finish_steps.PLUGIN_ZIP; zip_path.parent.mkdir(parents=True, exist_ok=True)
    zip_path.write_bytes(b'zip')
    cowork = {'status': 'awaiting_plugin_import', 'hooks': 'unverified', 'next': 'Open Claude Cowork and import this ZIP.'}
    state = dict(base_state(loc, {}, cowork=cowork), cowork_plugin_imported=finish_steps.plugin_digest(loc))
    rows = {c['component']: c for c in diagnostics(loc, monkeypatch, state)['checks']}
    assert 'Claude Cowork hooks' not in rows and rows['Claude Cowork plugin']['status'] == 'done'
    assert rows['Claude Cowork plugin']['detail'].startswith('Cowork plugin imported.')


def test_save_report_offers_downloads_and_says_where_it_went(loc, monkeypatch):
    from pmsetup import gui
    (loc.home / 'Downloads').mkdir()
    asked = []

    def save(parent, title, suggested, kinds):
        asked.append(suggested)
        return suggested, kinds
    monkeypatch.setattr(gui.QFileDialog, 'getSaveFileName', save)
    win = window(loc)
    win.diagnostic_report = '{"format": 1}'
    win.save_report()
    path = Path(asked[0])
    assert path.parent == loc.home / 'Downloads' and path.name.startswith('project-memory-diagnostics-')
    assert path.read_text() == '{"format": 1}'
    # 7.8.0: said the short way, from the home folder, and the button says so too
    assert win.report_saved.text() == 'Saved to ' + str(Path('Downloads') / path.name) and not win.report_saved.isHidden()
    assert win.save_report_button.text() == 'Saved ✓'
    close(win)


def test_setup_passes_the_engines_checkpoint_text_through_unchanged():
    # F59 wording (Hook feedback) lives in the engine (memory_v65_watch_scheduler.py); the
    # dispatcher copies the engine's output byte for byte and records only a closed code.
    source = (ROOT / 'hook.py').read_text(encoding='utf-8')
    assert 'sys.stdout.buffer.write(child.stdout)' in source
    assert 'CHECKPOINT REQUEST' not in source


# F51: what Setup could not finish, the project's background chores finish

from test_search_model_667 import fake_ollama, make_project, package_or_engine, worker  # noqa: E402,F401


def plan_file(project):
    return project / 'project_memory/runtime/background/search-vectors-plan.json'


def needs_plans(engine):
    if not (engine / 'codex-skills-folder/project-memory/scripts/memory_v65_search_plan.py').is_file():
        pytest.skip('needs a 6.6.8 engine (PROJECT_MEMORY_TEST_ENGINE)')


def test_a_stopped_switch_is_handed_to_the_background_chores(tmp_path, package_or_engine):
    needs_plans(package_or_engine)
    with fake_ollama() as (endpoint, _):
        project = make_project(tmp_path, package_or_engine, endpoint, count=12)
        stop = tmp_path / 'stop'; stop.write_text('stop')
        result, _ = worker(project, package_or_engine, '--model', 'qwen3-embedding:4b', 'switch', stop_file=stop)
        assert result['state'] == 'not_switched'
        plan = json.loads(plan_file(project).read_text())
        assert (plan['action'], plan['model'], plan['previous_model']) == ('switch', 'qwen3-embedding:4b',
                                                                           'qwen3-embedding:0.6b')
        assert 'in the background' in result['line']
        # The next run that finishes removes it.
        done, _ = worker(project, package_or_engine, '--model', 'qwen3-embedding:4b', 'switch')
        assert done['state'] == 'switched', done
        assert not plan_file(project).exists()


def test_a_finished_prepare_leaves_nothing_and_plan_hands_over_without_work(tmp_path, package_or_engine):
    needs_plans(package_or_engine)
    with fake_ollama() as (endpoint, seen):
        project = make_project(tmp_path, package_or_engine, endpoint, count=6)
        result, _ = worker(project, package_or_engine, 'prepare')
        assert result['state'] == 'complete'
        assert not plan_file(project).exists()
        calls = len(seen)
        handed, _ = worker(project, package_or_engine, '--model', 'qwen3-embedding:4b', 'plan')
        assert handed['state'] == 'handed_over' and len(seen) == calls        # no note was embedded here
        plan = json.loads(plan_file(project).read_text())
        assert (plan['action'], plan['model']) == ('switch', 'qwen3-embedding:4b')
        assert 'Brass' not in plan_file(project).read_text() and 'brass' not in plan_file(project).read_text()


def test_the_worker_holds_the_chores_lock_while_it_works(tmp_path, package_or_engine, monkeypatch):
    needs_plans(package_or_engine)
    from pmsetup import search_vectors
    with fake_ollama() as (endpoint, _):
        project_path = make_project(tmp_path, package_or_engine, endpoint, count=4)
        project = search_vectors.Project(package_or_engine, project_path)
        folder = project.memory / 'runtime/background'
        with search_vectors.handed_over(project, 'prepare', None, None) as hand_over:
            assert project.background._lock(str(folder)) is None        # a drain now would exit at once
            hand_over({'state': 'stopped', 'to_fill': 4, 'published': 1, 'skipped': 0})
        held = project.background._lock(str(folder))
        assert held is not None
        project.background._unlock(held)
        assert json.loads(plan_file(project_path).read_text())['action'] == 'prepare'


def test_no_time_left_hands_the_project_over(tmp_path):
    from pmsetup import search_vectors
    from threading import Event
    (tmp_path / 'A' / 'project_memory').mkdir(parents=True)
    (tmp_path / 'A' / 'project_memory/config.yaml').write_text('embeddings:\n  model: "qwen3-embedding:0.6b"\n')
    calls = []

    def runner(loc, project, action, *, model, seconds, on_event, cancel):
        calls.append((action, model))
        return {'state': 'handed_over'}
    results = [{'name': 'A', 'project': str(tmp_path / 'A'), 'state': 'installed'}]
    search_vectors.prepare_projects(None, results, 'qwen3-embedding:4b', lambda *a: None, Event(), budget=5,
                                    runner=runner)
    assert calls == [('plan', 'qwen3-embedding:4b')]
    assert results[0]['search_vectors']['state'] == 'later'
    from pmsetup import finish_steps
    line = finish_steps.search_status(results, 'Qwen3 Embedding 4B')['detail']
    assert 'in the background while the project is in use' in line
