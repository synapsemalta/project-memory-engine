# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The Control panel icon on the desktop: a double-click opens the control panel in the browser, without Setup.

Every test uses a desktop folder of its own (a fake one) and throwaway Setup folders: none reaches the real desktop.
No browser, dialog or shortcut maker runs here: they are played, except Windows' own shortcut maker in one
Windows-only test, which writes into a test folder.
"""
import base64
import inspect
import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from pmsetup import VERSION, desktop_icon as di
from pmsetup.system import Host, Locations, SetupError, digest, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
LINK = 'http://127.0.0.1:5555/open?t=' + 'a' * 43
posix = pytest.mark.skipif(os.name == 'nt', reason='a Mac launcher run by /bin/sh')


def mac(tmp_path):
    """The Mac icon's tests run on any system: Setup's code follows loc.system, never the machine."""
    home = tmp_path.resolve() / 'machome'
    home.mkdir()
    return Locations('Darwin', home, home / 'setup-data', ROOT)


def windows(tmp_path):
    home = tmp_path.resolve() / 'winhome'
    home.mkdir()
    return Locations('Windows', home, home / 'setup-data', ROOT)


def panel_installed(loc, version=VERSION):
    """What the icon needs: the installed release's panel and private Python (empty stand-ins)."""
    release = loc.data / 'releases' / version
    (release / 'app').mkdir(parents=True, exist_ok=True)
    (release / 'app' / 'panel.py').write_text('')
    python = release / 'python' / ('python.exe' if loc.system == 'Windows' else 'bin/python3')
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text('')
    if loc.system == 'Windows':
        (release / 'python' / 'pythonw.exe').write_bytes(b'')
    state = read_json(loc.state_file)
    state.update(format=2, product_version=version)
    write_json(loc.state_file, state)
    return release


class FakeShortcuts:
    """Plays Windows' shortcut maker and reader: a "shortcut" here is a small JSON file naming its program and
    arguments. Records what it was asked to make and which shortcuts it read."""

    def __init__(self):
        self.calls, self.reads = [], []

    def __call__(self, args, *, timeout=30, env=None, cwd=None, input=None):
        assert args[0] == 'powershell.exe'
        path = Path(env['PM_SHORTCUT'])
        if args[-1] == di.READ_SCRIPT:
            self.reads.append(path)
            try:
                value = json.loads(path.read_text())
            except ValueError:                  # changed by the person: it runs something else now
                value = {'target': 'C:\\Other\\program.exe', 'arguments': '--other'}
            lines = [base64.b64encode(value[k].encode('utf-8')).decode('ascii') for k in ('target', 'arguments')]
            return SimpleNamespace(returncode=0, stdout='\n'.join(lines) + '\n', stderr='')
        assert args[-1] == di.SHORTCUT_SCRIPT
        self.calls.append({key: env[key] for key in ('PM_SHORTCUT', 'PM_TARGET', 'PM_ARGUMENTS', 'PM_FOLDER',
                                                      'PM_ICON', 'PM_DESCRIPTION')})
        path.write_text(json.dumps({'target': env['PM_TARGET'], 'arguments': env['PM_ARGUMENTS']}))
        return SimpleNamespace(returncode=0, stdout='', stderr='')


class Person:
    """Plays the person reading a message: records it, and answers Open Setup or not."""

    def __init__(self, open_setup=False):
        self.told, self.open_setup = [], open_setup

    def __call__(self, message, offer):
        self.told.append((message, offer))
        return self.open_setup


# ---------------------------------------------------------------- the Mac app
def test_the_mac_icon_is_a_small_app_that_runs_the_version_free_launcher(tmp_path):
    loc, desktop = mac(tmp_path), tmp_path / 'FakeDesktop'
    release = panel_installed(loc)
    state = read_json(loc.state_file)
    line = di.create(loc, state, desktop)
    app = desktop / 'Project Memory Control Panel.app'
    info = plistlib.loads((app / 'Contents/Info.plist').read_bytes())
    assert info['CFBundleIdentifier'] == di.BUNDLE_ID and info['CFBundleExecutable'] == di.PROGRAM
    assert info['CFBundleName'] == 'Project Memory Control Panel' and info['LSUIElement'] is True
    assert (app / 'Contents/Resources' / di.ICNS).read_bytes() == (ROOT / 'assets' / di.ICNS).read_bytes()
    program = (app / 'Contents/MacOS' / di.PROGRAM).read_text()
    # The app never names a version or a release: updates leave it alone.
    assert di.data_line(loc) in program.splitlines() and 'releases' not in program and VERSION not in program
    if os.name != 'nt':
        assert os.stat(app / 'Contents/MacOS' / di.PROGRAM).st_mode & 0o111
        assert os.stat(di.shell_path(loc)).st_mode & 0o111
    launcher = di.shell_path(loc).read_text()
    assert str(release / 'python/bin/python3') in launcher and str(di.script_path(loc)) in launcher
    script = di.script_path(loc).read_text()
    assert repr(str(release / 'app')) in script and repr(str(loc.data)) in script
    entry = state['desktop_icon']
    assert entry['state'] == 'added' and entry['path'] == str(app) and entry['kind'] == 'mac_app'
    assert line == 'Project Memory Control Panel is on your desktop: double-click it to open the control panel.'
    assert [p.name for p in desktop.iterdir()] == [app.name], 'nothing half-made is left beside it'


@posix
def test_the_mac_program_and_launcher_are_plain_shell_scripts(tmp_path):
    loc = mac(tmp_path)
    folder = tmp_path / 'scripts'
    folder.mkdir()
    (folder / 'program').write_bytes(di.mac_program(loc, '/Applications/Project Memory Setup.app'))
    (folder / 'launcher').write_bytes(di.shell_launcher(loc))
    for name in ('program', 'launcher'):
        out = subprocess.run(['/bin/sh', '-n', str(folder / name)], capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
    program = (folder / 'program').read_text()
    # Not set up, or a launcher that cannot start: a plain message that can open Setup (the copy that made it, else
    # the one macOS knows by its identifier).
    assert di.NOT_SET_UP.replace("'", "'\"'\"'") in program and di.MISSING.replace("'", "'\"'\"'") in program
    assert "setup='/Applications/Project Memory Setup.app'" in program and 'open -b com.projectmemory.setup' in program


def test_the_message_buttons_are_counted_from_a_list():
    """Written inline, "count of (rest of argv)" counts 0 on macOS 15, which would stop the dialog showing."""
    script = '\n'.join(di.DIALOG_SCRIPT)
    assert 'set choices to items 2 thru -1 of argv' in script and 'default button (length of choices)' in script
    assert 'rest of argv' not in script


def test_with_no_icon_asked_for_setup_never_looks_at_the_desktop(loc, monkeypatch):
    """macOS protects the desktop folder: looking there would make it ask for access in the middle of an unrelated
    Install / update. Until the person asks for the icon, What's left, Install / update, Uninstall and Go back never
    look at it."""
    panel_installed(loc)
    desktop = di.desktop_folder(loc)
    seen = []
    for name in ('exists', 'is_symlink', 'is_dir', 'is_file', 'iterdir', 'stat'):
        original = getattr(Path, name)

        def watched(self, *args, _original=original, **kwargs):
            if self == desktop or desktop in self.parents:
                seen.append(self)
            return _original(self, *args, **kwargs)
        monkeypatch.setattr(Path, name, watched)
    state = read_json(loc.state_file)
    assert di.status(loc, state)['state'] == 'absent'
    assert di.refresh(loc, state) is None
    assert di.remove(loc, state) is None
    assert di.repoint(loc, state, loc.release, '7.5.0') is None
    assert seen == []


def test_a_test_home_never_gives_the_real_desktop(tmp_path):
    for loc in (mac(tmp_path), windows(tmp_path)):
        assert di.desktop_folder(loc) == loc.home / 'Desktop' and loc.home != Path.home()


def test_something_else_with_the_name_is_left_alone(tmp_path):
    loc, desktop = mac(tmp_path), tmp_path / 'FakeDesktop'
    panel_installed(loc)
    other = desktop / 'Project Memory Control Panel.app' / 'Contents'
    other.mkdir(parents=True)
    (other / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'com.example.other'}))
    state = read_json(loc.state_file)
    with pytest.raises(SetupError) as error:
        di.create(loc, state, desktop)
    assert error.value.code == 'DESKTOP_ICON_TAKEN' and 'left it as it is' in str(error.value)
    assert 'desktop_icon' not in state and (other / 'Info.plist').is_file()
    state['desktop_icon'] = {'state': 'added', 'path': str(other.parent)}
    assert di.remove(loc, state).startswith('Kept Project Memory Control Panel.app on the desktop')
    assert (other / 'Info.plist').is_file()


def test_a_refused_desktop_says_where_to_allow_it(tmp_path, monkeypatch):
    loc, desktop = mac(tmp_path), tmp_path / 'FakeDesktop'
    panel_installed(loc)

    def refused(loc, target):
        raise PermissionError(1, 'Operation not permitted')
    monkeypatch.setattr(di, '_write_mac_app', refused)
    state = read_json(loc.state_file)
    with pytest.raises(SetupError) as error:
        di.create(loc, state, desktop)
    assert error.value.code == 'DESKTOP_ICON_DENIED' and 'Files and Folders' in error.value.remedy
    assert 'desktop_icon' not in state


def test_without_the_control_panel_there_is_nothing_to_open(tmp_path):
    loc = mac(tmp_path)
    assert di.status(loc, {})['state'] == 'unavailable'
    with pytest.raises(SetupError) as error:
        di.create(loc, {}, tmp_path / 'FakeDesktop')
    assert error.value.code == 'PANEL_NOT_INSTALLED' and not (tmp_path / 'FakeDesktop').exists()


# ---------------------------------------------------------------- Install / update, Uninstall, Go back
def test_install_update_keeps_the_icon_on_the_installed_release(tmp_path):
    loc, desktop = mac(tmp_path), tmp_path / 'FakeDesktop'
    panel_installed(loc)
    state = read_json(loc.state_file)
    di.create(loc, state, desktop)
    app = desktop / 'Project Memory Control Panel.app'
    program = (app / 'Contents/MacOS' / di.PROGRAM).read_bytes()
    di.shell_path(loc).write_text('#!/bin/sh\nexec /an/older/release/python3 "$@"\n')
    di.refresh(loc, state, desktop)
    assert di.shell_path(loc).read_bytes() == di.shell_launcher(loc), 'the launcher names this release again'
    assert (app / 'Contents/MacOS' / di.PROGRAM).read_bytes() == program, 'the app itself is left as it is'
    assert state['desktop_icon']['state'] == 'added' and state['desktop_icon']['version'] == VERSION
    # The person dragged it to the Trash: it is not put back, and next time the box comes unticked.
    shutil.rmtree(app)
    di.refresh(loc, state, desktop)
    assert state['desktop_icon']['state'] == 'declined' and not app.exists()
    assert not di.shell_path(loc).exists() and not di.script_path(loc).exists()


def test_install_update_and_uninstall_look_after_the_icon():
    from pmsetup.engine import Engine
    assert 'desktop_icon.refresh(self.loc, self.state)' in inspect.getsource(Engine.install)
    source = inspect.getsource(Engine.uninstall)
    assert source.index("if not self.state.get('projects'):") < source.index('desktop_icon.remove(self.loc, self.state)')


def test_uninstall_with_no_project_left_takes_the_icon_away(tmp_path):
    from pmsetup.engine import Engine
    loc, desktop = mac(tmp_path), tmp_path / 'FakeDesktop'
    panel_installed(loc)
    di.put_on_desktop(loc, desktop)
    app = desktop / 'Project Memory Control Panel.app'
    assert app.is_dir()
    state = Engine(loc).uninstall([])
    assert not app.exists() and 'desktop_icon' not in state and not di.shell_path(loc).exists()
    assert 'Removed the Control panel icon from the desktop.' in state['uninstall_preserved']


def test_uninstall_with_projects_left_keeps_the_icon(tmp_path):
    from pmsetup.engine import Engine
    loc, desktop = mac(tmp_path), tmp_path / 'FakeDesktop'
    panel_installed(loc)
    di.put_on_desktop(loc, desktop)
    state = read_json(loc.state_file)
    state['projects'] = {str(tmp_path / 'Website Redesign'): {'hosts': ['codex'], 'blocks': {}}}
    write_json(loc.state_file, state)
    Engine(loc).uninstall([])
    assert (desktop / 'Project Memory Control Panel.app').is_dir()


def test_go_back_points_the_icon_at_a_release_that_has_it_and_removes_it_otherwise(tmp_path):
    loc, desktop = mac(tmp_path), tmp_path / 'FakeDesktop'
    panel_installed(loc)
    state = read_json(loc.state_file)
    di.create(loc, state, desktop)
    earlier = panel_installed(loc, '7.7.0')
    assert di.repoint(loc, state, earlier, '7.7.0', desktop) is None
    assert str(earlier / 'python/bin/python3') in di.shell_path(loc).read_text()
    assert repr(str(earlier / 'app')) in di.script_path(loc).read_text()
    line = di.repoint(loc, state, loc.data / 'releases' / '7.6.0', '7.6.0', desktop)
    assert line == 'Removed the Control panel icon from the desktop (Project Memory 7.6.0 does not have it).'
    assert not (desktop / 'Project Memory Control Panel.app').exists() and 'desktop_icon' not in state


@pytest.mark.skipif(sys.platform == 'win32', reason='Go back on Windows also reads the real login items')
def test_go_back_to_a_release_without_it_takes_it_off_the_desktop(loc, tmp_path, monkeypatch):
    import test_rollback_672 as cases
    from pmsetup import rollback
    # 7.7.1: the release just before this one (7.7.0) has the icon too, so go back to one from before it (the rollback
    # helpers' fake runner plays the release they call PREV).
    target = cases.PREV if di._key(cases.PREV) < di._key(di.FIRST) else '7.6.0'
    monkeypatch.setattr(cases, 'PREV', target)
    cases.installed(loc)
    cases.release(loc, cases.VERSION)
    cases.release(loc, target)
    (loc.release / 'app' / 'panel.py').write_text('')
    cases.project(loc, 'Alpha', before=target)
    desktop = tmp_path / 'FakeDesktop'
    di.put_on_desktop(loc, desktop)
    rollback.Rollback(loc, runner=cases.Runner(loc), idle_probe=lambda p, h: []).apply(rollback.plan(loc))
    state = read_json(loc.state_file)
    assert not (desktop / 'Project Memory Control Panel.app').exists() and 'desktop_icon' not in state
    assert state['rollback']['desktop_icon_note'] == (f'Removed the Control panel icon from the desktop (Project Memory '
                                                      f'{target} does not have it).')


# ---------------------------------------------------------------- Windows
def test_the_windows_shortcut_runs_the_private_pythonw_and_follows_updates(tmp_path):
    loc, desktop, runner = windows(tmp_path), tmp_path / 'FakeDesktop', FakeShortcuts()
    release = panel_installed(loc)
    state = read_json(loc.state_file)
    di.create(loc, state, desktop, runner=runner)
    lnk = desktop / 'Project Memory Control Panel.lnk'
    entry = state['desktop_icon']
    assert lnk.is_file() and entry['sha256'] == digest(lnk) and entry['kind'] == 'windows_shortcut'
    call = runner.calls[0]
    assert call['PM_TARGET'] == str(release / 'python' / 'pythonw.exe'), 'pythonw: no console window'
    assert call['PM_ARGUMENTS'] == subprocess.list2cmdline(['-I', '-B', str(di.script_path(loc))])
    assert call['PM_ICON'] == str(loc.data / 'bin' / di.WINDOWS_ICON)
    assert (loc.data / 'bin' / di.WINDOWS_ICON).read_bytes() == (ROOT / 'assets' / di.ICO).read_bytes()
    assert not list((loc.data / 'bin').glob('pending*')), 'made in the data folder, then moved onto the desktop'
    # An update to another release points the shortcut at it; with nothing to change, it is left alone.
    entry['target'] = 'C:\\an\\older\\release\\python\\pythonw.exe'
    di.refresh(loc, state, desktop, runner=runner)
    assert len(runner.calls) == 2 and state['desktop_icon']['sha256'] == digest(lnk)
    di.refresh(loc, state, desktop, runner=runner)
    assert len(runner.calls) == 2 and runner.reads == [], 'unchanged: no need to read it'
    # Windows itself rewrote the file (link tracking), still running what Setup gave it: still Setup's.
    value = json.loads(lnk.read_text())
    lnk.write_text(json.dumps({**value, 'rewritten by': 'Windows'}))
    di.refresh(loc, state, desktop, runner=runner)
    assert runner.reads == [lnk] and len(runner.calls) == 2 and state['desktop_icon']['sha256'] == digest(lnk)
    assert 'note' not in state['desktop_icon']
    # Changed by the person: never rewritten or removed.
    lnk.write_bytes(b'changed by the person')
    di.refresh(loc, state, desktop, runner=runner)
    assert len(runner.calls) == 2 and state['desktop_icon']['note'] == 'changed_outside_setup'
    assert di.remove(loc, state, desktop, runner=runner).startswith('Kept Project Memory Control Panel.lnk on the desktop')
    assert lnk.read_bytes() == b'changed by the person'


def test_go_back_on_windows_points_the_shortcut_at_the_earlier_release_or_removes_it(tmp_path):
    loc, desktop, runner = windows(tmp_path), tmp_path / 'FakeDesktop', FakeShortcuts()
    panel_installed(loc)
    state = read_json(loc.state_file)
    di.create(loc, state, desktop, runner=runner)
    earlier = panel_installed(loc, '7.7.0')
    assert di.repoint(loc, state, earlier, '7.7.0', desktop, runner=runner) is None
    assert runner.calls[-1]['PM_TARGET'] == str(earlier / 'python' / 'pythonw.exe')
    assert state['desktop_icon']['sha256'] == digest(desktop / 'Project Memory Control Panel.lnk')
    assert di.repoint(loc, state, loc.release, '7.6.0', desktop, runner=runner).startswith('Removed')
    assert not (desktop / 'Project Memory Control Panel.lnk').exists()


@pytest.mark.skipif(sys.platform != 'win32', reason="Windows' own shortcut maker")
def test_windows_makes_a_real_shortcut_in_a_test_folder(tmp_path):
    loc, desktop = windows(tmp_path), tmp_path / 'FakeDesktop'
    release = panel_installed(loc)
    state = read_json(loc.state_file)
    di.create(loc, state, desktop)
    lnk = desktop / 'Project Memory Control Panel.lnk'
    target, arguments = di._read_shortcut(lnk)          # Windows' own reader, as Setup uses it
    assert os.path.normcase(target) == os.path.normcase(str(release / 'python' / 'pythonw.exe'))
    assert arguments == subprocess.list2cmdline(['-I', '-B', str(di.script_path(loc))])
    icon = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                           '(New-Object -ComObject WScript.Shell).CreateShortcut($env:PM_SHORTCUT).IconLocation'],
                          env=dict(os.environ, PM_SHORTCUT=str(lnk)), capture_output=True, text=True, timeout=120)
    assert os.path.normcase(icon.stdout.strip()).startswith(os.path.normcase(str(loc.data / 'bin' / di.WINDOWS_ICON)))
    assert di.ours(loc, state, lnk) and di.status(loc, state, desktop)['state'] == 'present'
    assert di.remove(loc, state, desktop) == 'Removed the Control panel icon from the desktop.' and not lnk.exists()


# ---------------------------------------------------------------- the double-click (launch)
def installed_data(tmp_path, *, version=VERSION, release=True, operation=None):
    data = tmp_path.resolve() / 'data'
    state = {'format': 2, 'product_version': version}
    if operation:
        state['operation'] = {'state': operation}
    write_json(data / 'installation.json', state)
    if release:
        folder = data / 'releases' / version
        (folder / 'app').mkdir(parents=True)
        (folder / 'app' / 'panel.py').write_text('')
        (folder / 'python' / 'bin').mkdir(parents=True)
        (folder / 'python' / 'bin' / 'python3').write_text('')
    return data


def test_a_double_click_opens_a_fresh_link_from_the_installed_release(tmp_path):
    data, started, opened, person = installed_data(tmp_path), [], [], Person()
    assert di.launch(['--data', str(data)], start=lambda where: started.append(where) or LINK,
                     opener=lambda url: opened.append(url) or True, tell=person, system='Darwin') == 0
    assert opened == [LINK] and person.told == []
    where = started[0]
    assert where.data == data and where.release == data / 'releases' / VERSION
    assert where.interpreter == where.release / 'python/bin/python3'


@pytest.mark.parametrize('case, message', [('not_set_up', di.NOT_SET_UP), ('missing', di.MISSING),
                                           ('updating', di.UPDATING), ('unreadable', di.MISSING)])
def test_what_stops_it_is_said_plainly_with_an_offer_to_open_setup(tmp_path, case, message):
    if case == 'not_set_up':
        data = tmp_path / 'nothing'
    else:
        data = installed_data(tmp_path, release=False, operation='running' if case == 'updating' else None)
        if case == 'unreadable':
            (data / 'installation.json').write_text('{not json')
    person, asked = Person(open_setup=True), []
    assert di.launch(['--data', str(data)], start=lambda where: pytest.fail('nothing to start'),
                     opener=lambda url: pytest.fail('nothing to open'), tell=person,
                     open_setup=lambda system, state: asked.append(system) or True, system='Darwin') == 0
    assert person.told == [(message, True)] and asked == ['Darwin']


def test_when_setup_cannot_be_found_it_says_so(tmp_path):
    person = Person(open_setup=True)
    di.launch(['--data', str(tmp_path / 'nothing')], tell=person, open_setup=lambda system, state: False,
              system='Darwin')
    assert person.told == [(di.NOT_SET_UP, True), (di.NO_SETUP, False)]


def test_a_panel_or_browser_problem_is_shown_with_what_to_do(tmp_path):
    data = installed_data(tmp_path)

    def refused(where):
        raise SetupError('PANEL_START_TIMEOUT', 'The control panel did not answer in time.', 'Try again.')
    person = Person()
    di.launch(['--data', str(data)], start=refused, opener=lambda url: True, tell=person, system='Darwin')
    assert person.told == [('The control panel did not answer in time.\n\nTry again.', True)]
    person = Person()
    di.launch(['--data', str(data)], start=lambda where: LINK, opener=lambda url: False, tell=person, system='Darwin')
    assert person.told == [(di.NO_BROWSER, True)]


def test_open_setup_prefers_the_copy_that_installed_this_release(tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr(di.subprocess, 'run', lambda command, **k: commands.append(command) or SimpleNamespace(returncode=1))
    app = tmp_path / 'Project Memory Setup.app'
    app.mkdir()
    assert di._open_setup('Darwin', {'setup_copy': {'path': str(app)}}) is False
    assert commands == [['/usr/bin/open', str(app)], ['/usr/bin/open', '-b', 'com.projectmemory.setup']]
    started = []
    monkeypatch.setattr(di.os, 'startfile', started.append, raising=False)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'Local'))
    installed = tmp_path / 'Local' / di.WINDOWS_SETUP
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b'')
    assert di._open_setup('Windows', {'setup_copy': {'path': str(tmp_path / 'gone.exe')}}) is True
    assert started == [str(installed)]


def test_the_launcher_needs_nothing_the_private_python_lacks():
    import test_runtime_imports_667 as runtime
    allowed = (set(sys.stdlib_module_names) | runtime.LOCAL | runtime.ENGINE_MODULES | runtime.RUNTIME_IMPORTS
               | {'__future__'})
    outside = runtime.closure('pmsetup/desktop_icon.py')[1]
    assert {name: where for name, where in outside.items() if name not in allowed} == {}


@posix
def test_the_launcher_runs_without_qt_and_hands_back_the_panels_link(tmp_path):
    """End to end in a Python that cannot load Qt (as the private Python): the launcher in Setup's data folder loads
    the release's own code, which starts the release's panel (a stand-in printing its link) and hands the link back.
    --print prints it instead of opening the browser."""
    loc = mac(tmp_path)
    app = loc.release / 'app'
    shutil.copytree(ROOT / 'pmsetup', app / 'pmsetup', ignore=shutil.ignore_patterns('__pycache__'))
    (app / 'panel.py').write_text(f'import json\nprint(json.dumps({{"ok": True, "url": {LINK!r}, "port": 5555}}), '
                                  'flush=True)\n')
    loc.interpreter.parent.mkdir(parents=True)
    loc.interpreter.symlink_to(sys.executable)
    write_json(loc.state_file, {'format': 2, 'product_version': VERSION})
    di.write_launcher(loc)
    no_qt = ('import runpy,sys;sys.modules["PySide6"]=None;script=sys.argv[1];sys.argv=[script,"--print"];'
             'runpy.run_path(script,run_name="__main__")')
    out = subprocess.run([sys.executable, '-I', '-B', '-c', no_qt, str(di.script_path(loc))],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {'ok': True, 'url': LINK}
    out = subprocess.run(['/bin/sh', str(di.shell_path(loc)), '--print'], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and json.loads(out.stdout.strip().splitlines()[-1]) == {'ok': True, 'url': LINK}
    # The release's files gone: the launcher exits with the code the Mac app answers with its own message.
    shutil.rmtree(app)
    out = subprocess.run([sys.executable, '-I', '-B', str(di.script_path(loc)), '--print'], capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == di.MISSING_EXIT and out.stdout == ''


# ---------------------------------------------------------------- What's left and the last page
def test_whats_left_row_is_never_a_step_left_to_do():
    for st in ({'state': 'present'}, {'state': 'absent'}, {'state': 'not_ours'}):
        row = di.finish_status(st, 'Darwin')
        assert row['state'] == 'info' and '—' not in row['detail']
    assert di.finish_status({'state': 'present'}, 'Darwin')['buttons'] == ['remove']
    assert 'Dock' in di.finish_status({'state': 'present'}, 'Darwin')['detail']
    assert 'Dock' not in di.finish_status({'state': 'present'}, 'Windows')['detail']
    assert di.finish_status({'state': 'absent'}, 'Windows')['buttons'] == ['add']
    assert di.finish_status({'state': 'not_ours'}, 'Windows')['buttons'] == []
    for text in (di.CHECKBOX, di.NOT_SET_UP, di.MISSING, di.UPDATING, di.NO_BROWSER, di.NO_SETUP):
        assert '—' not in text


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def shortcuts(monkeypatch):
    runner = FakeShortcuts()
    monkeypatch.setattr(di, 'run', runner)     # Windows: no shortcut maker runs in these tests
    return runner


def window(loc, app, desktop):
    from pmsetup.gui import SetupWindow
    win = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False, desktop=desktop)
    win.project_job.wait(5000); app.processEvents()
    win.show(); app.processEvents()
    return win


def finish_a_run(loc, app, win):
    import time
    from pmsetup.projects import inspect_project
    project = loc.home / 'Website Redesign'
    project.mkdir(exist_ok=True)
    win.selected = ['codex']; win.selected_projects = [inspect_project(project)]
    state = read_json(loc.state_file)
    state.update(format=2, integrations={'codex': {'status': 'installed'}},
                 projects={str(project): {'hosts': ['codex'], 'blocks': {}}},
                 project_results=[{'name': 'Website Redesign', 'project': str(project), 'state': 'installed',
                                   'changed': True, 'hosts': {'codex': {'state': 'installed'}},
                                   'checked_at': time.time()}])
    write_json(loc.state_file, state)
    win.installed(state); app.processEvents()


def test_the_last_page_offers_the_icon_and_closing_setup_puts_it_there(loc, app, tmp_path, shortcuts):
    desktop = tmp_path / 'FakeDesktop'
    panel_installed(loc)
    win = window(loc, app, desktop)
    finish_a_run(loc, app, win)
    box = win.desktop_icon_box
    assert box.isVisible() and box.isChecked() and box.text() == 'Put a Control panel icon on my desktop'
    assert win.step_desktop_icon.isHidden(), 'the box covers it while it waits'
    assert not di.item_path(loc, None, desktop).exists(), 'nothing until Setup closes'
    assert win.finish_text.text().startswith(('All done', 'Setup has done its part'))
    win.close(); app.processEvents()
    assert di.item_path(loc, None, desktop).exists()
    assert read_json(loc.state_file)['desktop_icon']['state'] == 'added'


def test_closing_with_the_box_unticked_is_remembered(loc, app, tmp_path, shortcuts):
    desktop = tmp_path / 'FakeDesktop'
    panel_installed(loc)
    win = window(loc, app, desktop)
    finish_a_run(loc, app, win)
    win.desktop_icon_box.setChecked(False)
    win.close(); app.processEvents()
    assert not di.item_path(loc, None, desktop).exists() and not desktop.exists()
    assert read_json(loc.state_file)['desktop_icon']['state'] == 'declined'
    again = window(loc, app, desktop)
    finish_a_run(loc, app, again)
    assert again.desktop_icon_box.isVisible() and not again.desktop_icon_box.isChecked(), 'offered, unticked'
    again.close(); app.processEvents()
    assert not desktop.exists()


def test_whats_left_adds_and_removes_the_icon_later(loc, app, tmp_path, shortcuts):
    desktop = tmp_path / 'FakeDesktop'
    panel_installed(loc)
    di.put_on_desktop(loc, desktop)
    win = window(loc, app, desktop)
    finish_a_run(loc, app, win)
    row = win.step_desktop_icon
    assert win.desktop_icon_box.isHidden() and not row.isHidden() and row.state == 'info'
    assert row not in win.finish_steps, 'an optional row: the checklist the frozen self-test counts is unchanged'
    assert not win.desktop_icon_remove.isHidden() and win.desktop_icon_add.isHidden()
    assert win.desktop_icon_remove.text() == 'Remove the desktop icon'
    win.desktop_icon_remove.click(); app.processEvents()
    assert not di.item_path(loc, None, desktop).exists()
    assert not win.desktop_icon_add.isHidden() and win.desktop_icon_remove.isHidden()
    assert win.desktop_icon_box.isHidden(), 'removed on purpose: closing Setup does not put it back'
    win.desktop_icon_add.click(); app.processEvents()
    assert di.item_path(loc, None, desktop).exists() and not win.desktop_icon_remove.isHidden()
    win.close(); app.processEvents()
    assert di.item_path(loc, None, desktop).exists()


def test_without_the_control_panel_neither_the_box_nor_the_row_shows(loc, app, tmp_path, shortcuts):
    desktop = tmp_path / 'FakeDesktop'
    win = window(loc, app, desktop)
    finish_a_run(loc, app, win)
    assert win.desktop_icon_box.isHidden() and win.step_desktop_icon.isHidden()
    win.close(); app.processEvents()
    assert not desktop.exists() and 'desktop_icon' not in read_json(loc.state_file)


def test_the_icon_files_ship_in_setups_assets():
    icns = (ROOT / 'assets' / di.ICNS).read_bytes()
    ico = (ROOT / 'assets' / di.ICO).read_bytes()
    assert icns[:4] == b'icns' and int.from_bytes(icns[4:8], 'big') == len(icns)
    assert ico[:4] == b'\x00\x00\x01\x00' and int.from_bytes(ico[4:6], 'little') == 7
    sources = (ROOT / 'assets' / 'ASSET-SOURCES.md').read_text(encoding='utf-8')
    assert di.ICNS in sources and di.ICO in sources
