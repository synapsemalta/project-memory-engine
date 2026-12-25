# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.5 Windows build 2: Windows' default 260-character path limit, and the consented switch Setup offers.

The first live Windows install (6.6.5) failed every engine
acceptance test that saves: the engine's private stage files sit deeper than 260
characters inside a store, and Windows ships with long paths off ([WinError 3] The system
cannot find the path specified). Hosted CI machines have long paths on, so it never showed
there. Setup now checks the machine setting before any change and offers a button that
asks Windows (its own permission prompt) to switch it on.
"""
import contextlib
import json
from pathlib import Path

import pytest

from pmsetup import long_paths
from pmsetup.system import Locations, SetupError


class Registry:
    HKEY_LOCAL_MACHINE = 'HKLM'
    KEY_READ = 0x20019
    KEY_WOW64_64KEY = 0x0100
    REG_SZ = 1
    REG_DWORD = 4

    def __init__(self, value=None, kind=4, key_missing=False):
        self.value, self.kind, self.key_missing = value, kind, key_missing
        self.opened = []

    def OpenKey(self, root, key, reserved, access):
        self.opened.append((root, key, reserved, access))
        if self.key_missing:
            raise FileNotFoundError(2, 'The system cannot find the file specified')
        return contextlib.nullcontext('handle')

    def QueryValueEx(self, handle, name):
        assert handle == 'handle' and name == 'LongPathsEnabled'
        if self.value is None:
            raise FileNotFoundError(2, 'The system cannot find the file specified')
        return self.value, self.kind


def test_the_machine_setting_is_read_exactly_and_never_changed():
    on = Registry(1)
    assert long_paths.enabled(registry=on)
    assert on.opened == [('HKLM', r'SYSTEM\CurrentControlSet\Control\FileSystem', 0, 0x20019 | 0x0100)]
    assert not long_paths.enabled(registry=Registry(0))
    assert not long_paths.enabled(registry=Registry(None)), 'An absent value is the Windows default: off'
    assert not long_paths.enabled(registry=Registry(key_missing=True))
    assert not long_paths.enabled(registry=Registry('1', kind=Registry.REG_SZ)), 'Only a DWORD 1 counts'


@pytest.mark.skipif(__import__('os').name == 'nt', reason='other systems only')
def test_other_systems_have_no_such_limit():
    assert long_paths.enabled() is True
    long_paths.require()


def test_setup_stops_with_the_button_when_long_paths_are_off():
    with pytest.raises(SetupError) as stopped:
        long_paths.require(registry=Registry(0))
    assert stopped.value.code == 'LONG_PATHS_OFF' and stopped.value.action == 'long_paths'
    assert str(stopped.value) == long_paths.OFF_MESSAGE and 'long file paths' in str(stopped.value)
    assert 'Turn on long paths' in stopped.value.remedy and 'Enable Win32 long paths' in stopped.value.remedy
    long_paths.require(registry=Registry(1))


def test_the_button_asks_windows_to_run_its_own_reg_exe_and_checks_the_result(monkeypatch):
    monkeypatch.setenv('SystemRoot', r'C:\Windows')
    registry, calls = Registry(0), []

    def run_elevated(executable, parameters, hwnd, timeout):
        calls.append((str(executable), parameters, hwnd, timeout))
        registry.value = 1
        return 0

    assert long_paths.turn_on(4242, run_elevated=run_elevated, registry=registry) is True
    executable, parameters, hwnd, timeout = calls[0]
    assert len(calls) == 1 and hwnd == 4242 and timeout == 300
    assert Path(executable).parts[-2:] == ('System32', 'reg.exe') and executable.startswith('C:\\Windows')
    assert parameters == ('add "HKLM\\SYSTEM\\CurrentControlSet\\Control\\FileSystem" '
                          '/v LongPathsEnabled /t REG_DWORD /d 1 /f')


def test_no_permission_prompt_when_long_paths_are_already_on():
    def never(*args):
        raise AssertionError('Windows must not be asked again')
    assert long_paths.turn_on(run_elevated=never, registry=Registry(1)) is False


def test_a_declined_permission_prompt_leaves_setup_waiting_with_a_clear_message():
    def declined(*args):
        error = OSError(22, 'The operation was canceled by the user.')
        error.winerror = 1223
        raise error
    with pytest.raises(SetupError) as stopped:
        long_paths.turn_on(run_elevated=declined, registry=Registry(0))
    assert stopped.value.code == 'LONG_PATHS_DECLINED' and stopped.value.action == 'long_paths'
    assert 'declined' in str(stopped.value)


@pytest.mark.parametrize('exit_code', [0, 1])
def test_long_paths_still_off_afterwards_is_reported_not_assumed(exit_code):
    with pytest.raises(SetupError) as stopped:
        long_paths.turn_on(run_elevated=lambda *args: exit_code, registry=Registry(0))
    assert stopped.value.code == 'LONG_PATHS_FAILED' and stopped.value.action == 'long_paths'
    assert str(stopped.value).startswith(long_paths.STILL_OFF) and 'workplace' in str(stopped.value)


def test_other_launch_failures_are_reported_with_the_same_next_step():
    def broken(*args):
        error = OSError(2, 'The system cannot find the file specified')
        error.winerror = 2
        raise error
    with pytest.raises(SetupError) as stopped:
        long_paths.turn_on(run_elevated=broken, registry=Registry(0))
    assert stopped.value.code == 'LONG_PATHS_FAILED' and stopped.value.remedy == long_paths.REMEDY


def windows_loc(tmp_path):
    root = Path(__file__).resolve().parents[1]
    home = tmp_path.resolve() / 'home'
    home.mkdir()
    return Locations('Windows', home, home / 'setup-data', root)


def test_windows_install_stops_before_any_change_when_long_paths_are_off(tmp_path, monkeypatch):
    from pmsetup.engine import Engine
    loc = windows_loc(tmp_path)
    monkeypatch.setattr(long_paths, 'enabled', lambda **kw: False)
    inspected = []
    monkeypatch.setattr(Engine, 'check_existing_integrations', lambda self, selected: inspected.append(selected))
    with pytest.raises(SetupError) as stopped:
        Engine(loc).preflight(['codex'])
    assert stopped.value.code == 'LONG_PATHS_OFF' and stopped.value.action == 'long_paths'
    assert not inspected and not loc.data.exists() and not loc.state_file.exists()


def test_the_mac_install_never_consults_the_windows_setting(loc, monkeypatch):
    from pmsetup.engine import Engine
    if loc.system == 'Windows':
        pytest.skip('Mac locations only')
    monkeypatch.setattr(long_paths, 'require', lambda **kw: (_ for _ in ()).throw(AssertionError('consulted')))
    monkeypatch.setattr(Engine, 'check_existing_integrations',
                        lambda self, selected: (_ for _ in ()).throw(SetupError('STOP_HERE', 'reached')))
    with pytest.raises(SetupError) as stopped:
        Engine(loc).preflight(['codex'])
    assert stopped.value.code == 'STOP_HERE'


@pytest.mark.parametrize('on', [True, False])
def test_the_setup_check_shows_the_windows_setting(tmp_path, monkeypatch, on):
    from pmsetup.engine import Engine
    import pmsetup.engine as module
    loc = windows_loc(tmp_path)
    monkeypatch.setattr(long_paths, 'enabled', lambda **kw: on)
    monkeypatch.setattr(module, 'detect_hosts', lambda loc: [])
    monkeypatch.setattr('pmsetup.legacy.inspect_legacy', lambda loc, selected: [])
    report = json.loads(Engine(loc).diagnostics(test_search=False))
    row = next(c for c in report['checks'] if c['component'] == 'Windows long paths')
    assert row['status'] == ('on' if on else 'needs_attention')
    assert ('Turn on long paths' in row['detail']) is (not on)


def test_the_window_offers_the_button_instead_of_retry_and_carries_on_after_it(loc, monkeypatch):
    from PySide6.QtWidgets import QApplication, QLabel
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    window.pages.setCurrentIndex(2)
    window.failed('LONG_PATHS_OFF', long_paths.OFF_MESSAGE, long_paths.REMEDY, 'long_paths')
    assert window.long_paths_card.isVisibleTo(window) and window.error_long_paths.isVisibleTo(window)
    assert not window.retry_button.isVisibleTo(window) and not window.progress_detail.isVisibleTo(window)
    assert not window.long_paths_status.isVisibleTo(window), 'The plain first ask carries no error line'
    texts = [w.text() for w in window.long_paths_card.findChildren(QLabel)]
    assert long_paths.TITLE in texts and long_paths.HINT in texts and long_paths.WORK_NOTE in texts
    asked, starts = [], []
    monkeypatch.setattr(long_paths, 'turn_on', lambda hwnd: asked.append(hwnd) or True)
    monkeypatch.setattr(window, 'start_install', lambda: starts.append(True))
    window.turn_on_long_paths()
    assert len(asked) == 1 and starts == [True]
    window.failed('ACCEPTANCE_FAILED', 'Tests failed.', 'Keep the report.', 'retry')
    assert window.retry_button.isVisibleTo(window) and not window.long_paths_card.isVisibleTo(window)
    assert window.progress_detail.isVisibleTo(window) and window.progress_detail.text() == 'Tests failed.'
    window.close(); app.processEvents()


def test_a_declined_prompt_keeps_the_button_on_screen(loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    window.pages.setCurrentIndex(2)

    def declined(hwnd):
        raise SetupError('LONG_PATHS_DECLINED', long_paths.DECLINED,
                         long_paths.REMEDY, action='long_paths')
    starts = []
    monkeypatch.setattr(long_paths, 'turn_on', declined)
    monkeypatch.setattr(window, 'start_install', lambda: starts.append(True))
    window.turn_on_long_paths()
    assert not starts and window.long_paths_card.isVisibleTo(window) and window.error_long_paths.isVisibleTo(window)
    assert window.long_paths_status.isVisibleTo(window) and window.long_paths_status.text() == long_paths.DECLINED
    window.close(); app.processEvents()


def test_windows_build_two_is_named_in_the_report_and_only_on_windows(tmp_path, monkeypatch):
    # Follows the current respin (build 3 since the Git/stdin fix); never shown on the Mac.
    from pmsetup import build_label, VERSION, WINDOWS_BUILD
    import pmsetup.engine as module
    label = f'Windows build {WINDOWS_BUILD}' if WINDOWS_BUILD > 1 else ''   # 6.6.6: a first build has none
    assert build_label('Windows') == label and build_label('Darwin') == ''
    loc = windows_loc(tmp_path)
    monkeypatch.setattr(long_paths, 'enabled', lambda **kw: True)
    monkeypatch.setattr(module, 'detect_hosts', lambda loc: [])
    monkeypatch.setattr('pmsetup.legacy.inspect_legacy', lambda loc, selected: [])
    report = json.loads(module.Engine(loc).diagnostics(test_search=False))
    assert report.get('build', '') == label and report['product_version'] == VERSION
    row = next(c for c in report['checks'] if c['component'] == 'Setup application')
    assert row.get('detail', '') == label and row['version'] == VERSION


def test_the_mac_window_and_report_carry_no_windows_build(loc, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pmsetup.gui import SetupWindow
    from pmsetup.system import Host
    import pmsetup.engine as module
    if loc.system == 'Windows':
        pytest.skip('Mac locations only')
    app = QApplication.instance() or QApplication([])
    window = SetupWindow(loc, hosts=[Host('codex', 'Codex', True)], auto_hook_check=False)
    window.project_job.wait(3000); app.processEvents()
    assert 'build' not in window.footer.text()
    window.close(); app.processEvents()
    monkeypatch.setattr(module, 'detect_hosts', lambda loc: [])
    monkeypatch.setattr('pmsetup.legacy.inspect_legacy', lambda loc, selected: [])
    report = json.loads(module.Engine(loc).diagnostics(test_search=False))
    assert 'build' not in report
    assert not any(c['component'] == 'Windows long paths' for c in report['checks'])


def _observed_setting():
    """The real machine's value as `reg query` reports it, named in the test id for the log."""
    import os
    import subprocess
    if os.name != 'nt':
        return 'not-windows'
    out = subprocess.run([str(long_paths.reg_exe()), 'query', 'HKLM\\' + long_paths.KEY, '/v', long_paths.VALUE],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        return 'absent'
    return 'on' if out.stdout.split()[-1:] == ['0x1'] else 'off'


@pytest.mark.parametrize('observed', [_observed_setting()])
def test_the_real_windows_setting_is_read_like_reg_query(observed):
    if observed == 'not-windows':
        pytest.skip('the real Windows setting')
    assert long_paths.enabled() is (observed == 'on')
