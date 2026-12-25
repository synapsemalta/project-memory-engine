# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys


# 6.7.0 Windows build 2 (W26): while Setup's window is open on Windows it holds this named
# mutex. The installer (AppMutex in tools/windows-installer.iss) then asks the person to close
# Setup and never closes any program itself.
INSTALLER_MUTEX = 'ProjectMemorySetupRunning'
_held_mutex = None


def hold_installer_mutex():
    global _held_mutex
    import os
    if os.name != 'nt' or _held_mutex:
        return _held_mutex
    import ctypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    _held_mutex = kernel.CreateMutexW(None, False, INSTALLER_MUTEX)   # released by Windows when Setup exits
    return _held_mutex


X11_FIRST = 'xcb;wayland'


def linux_child_environment(after_qt=False):
    """Linux, the built Setup: its packaging points LD_LIBRARY_PATH (and Qt's own variables) at Setup's bundled
    libraries. The loader read them when Setup started, so from then on the programs Setup starts (a file manager,
    a browser, systemctl, an AI app's command line, Project Memory's own Python) get the environment Setup itself
    was started with. Qt's variables go once Qt has read them (after_qt).

    The screen: X11 first, which every desktop answers (a Wayland one through its own XWayland) and which gives the
    window the desktop's own title bar; Wayland itself where X11 does not answer. A choice the person made in
    QT_QPA_PLATFORM stands."""
    import os
    if not (getattr(sys, 'frozen', False) and sys.platform.startswith('linux')):
        return
    if after_qt:
        for name in ('QT_PLUGIN_PATH', 'QML2_IMPORT_PATH'):
            os.environ.pop(name, None)
        if os.environ.get('QT_QPA_PLATFORM') == X11_FIRST:
            os.environ.pop('QT_QPA_PLATFORM')
        return
    os.environ.setdefault('QT_QPA_PLATFORM', X11_FIRST)
    original = os.environ.pop('LD_LIBRARY_PATH_ORIG', None)
    if original is not None:
        os.environ['LD_LIBRARY_PATH'] = original
    elif os.environ.get('LD_LIBRARY_PATH', '').split(os.pathsep)[0] == getattr(sys, '_MEIPASS', None):
        os.environ.pop('LD_LIBRARY_PATH', None)


def zstd_probe():
    """Linux self-test: Setup unpacks Ollama's .tar.zst download itself (zstandard is in the built bundle)."""
    import io, tarfile, tempfile
    import zstandard
    from pmsetup.downloads import extract_archive
    with tempfile.TemporaryDirectory(prefix='pm-zstd-probe-') as raw:
        body = io.BytesIO()
        with tarfile.open(fileobj=body, mode='w') as packed:
            info = tarfile.TarInfo('bin/ollama'); data = b'#!/bin/sh\nexit 0\n'; info.size = len(data); info.mode = 0o755
            packed.addfile(info, io.BytesIO(data))
        archive = Path(raw) / 'probe.tar.zst'
        archive.write_bytes(zstandard.ZstdCompressor().compress(body.getvalue()))
        extract_archive(archive, Path(raw) / 'out')
        return (Path(raw) / 'out/bin/ollama').read_bytes() == data


def main():
    linux_child_environment()
    parser = argparse.ArgumentParser(description='Project Memory Setup')
    parser.add_argument('--data-dir', type=Path, help='Separate installer state location (testing or portable use)')
    parser.add_argument('--diagnostics', action='store_true')
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('--self-test-report', type=Path)
    parser.add_argument('--screenshot', type=Path)
    parser.add_argument('--uninstall', action='store_true')
    # 7.6.0: the control panel's Open in Setup starts Setup on the page a flag needs.
    parser.add_argument('--page', choices=('setup', 'whats-left', 'move', 'families', 'uninstall', 'diagnostics'))
    args = parser.parse_args()
    from pmsetup.system import Locations
    loc = Locations.current(data=args.data_dir)
    if args.self_test:
        from pmsetup.engine import Engine
        from pmsetup.system import run, digest
        from PySide6.QtCore import qVersion
        manifest = Engine(loc).manifest()
        result = {'ok': True, 'product': manifest['product_version'], 'engine': manifest['engine_version'], 'qt': qVersion(), 'platform': loc.platform_key}
        runtime = loc.bundle / 'runtime/python'
        if not runtime.exists(): runtime = loc.bundle / '.runtime/python'
        python = runtime / ('python.exe' if loc.system == 'Windows' else 'bin/python3')
        # Isolated mode ignores PYTHONDONTWRITEBYTECODE. Explicit -B keeps the
        # runtime probe from rewriting resources inside the signed application.
        # 6.6.7 (F48): the same probe Install / update runs, on the application files copied
        # the way a release gets them: the activation helper and every module it loads later
        # (psutil was missing from the first builds).
        import tempfile
        from pmsetup import RUNTIME_PROBE, RUNTIME_REQUIREMENTS
        from pmsetup.engine import copy_application
        with tempfile.TemporaryDirectory(prefix='pm-runtime-probe-') as raw:
            copy_application(loc.bundle, Path(raw) / 'app')
            probe = run([python, '-I', '-B', '-c', RUNTIME_PROBE, Path(raw) / 'app'], timeout=120)
        result['runtime'] = json.loads(probe.stdout) if probe.returncode == 0 else {'error':probe.stderr[-1000:]}
        result['ok'] = probe.returncode == 0 and all(result['runtime'].get(name) == version for name, version
                                                     in (item.split('==') for item in RUNTIME_REQUIREMENTS))
        if loc.system == 'Windows':
            result['pythonw_present'] = (runtime/'pythonw.exe').is_file()
            result['ok'] = result['ok'] and result['pythonw_present']
        result['payloads_verified'] = all(digest(loc.bundle/'payloads'/item['file']) == item['sha256'] for item in manifest['payloads'].values())
        result['ok'] = result['ok'] and result['payloads_verified']
        # Exercise the frozen GUI imports, real icon resource and process library
        # with disposable settings. No host discovery, upgrade or approval occurs.
        import tempfile
        import psutil
        from PySide6.QtWidgets import QApplication
        from pmsetup.gui import SetupWindow
        from pmsetup.system import Host
        app = QApplication.instance() or QApplication([])
        linux_child_environment(after_qt=True)
        # Linux has no Cowork (Setup does not offer it there): the probe selects the apps this system offers.
        probe_hosts = [Host('codex','Codex',True), Host('claude-code','Claude Code',True)]
        if loc.system != 'Linux':
            probe_hosts.append(Host('cowork','Claude Cowork',True))
        if loc.system == 'Linux':
            try:
                result['zstd_ready'] = zstd_probe()
            except Exception as error:  # noqa: BLE001 - reported, and the self-test fails
                result['zstd_ready'] = False; result['zstd_error'] = type(error).__name__
            result['ok'] = result['ok'] and result['zstd_ready']
        with tempfile.TemporaryDirectory(prefix='pm-setup-ui-probe-') as raw:
            home = Path(raw).resolve()
            fixture = Locations(loc.system, home, home/'setup', loc.bundle)
            window = SetupWindow(fixture, hosts=probe_hosts, auto_hook_check=False)
            window.project_job.wait(3000); app.processEvents()
            from PySide6.QtGui import QIcon
            hooks_icon = QIcon(str(fixture.bundle/'assets/codex-hooks.svg')).pixmap(34, 34)
            # 6.6.2 added the "Claude Code saving" project column and What's left step; 6.6.7 the
            # "Remove older Project Memory notes" and "Search by meaning" steps; 6.7.4 the "These
            # projects haven't used the new version yet" step; 7.1.1 the "Claude Code chat logs" step; 7.2 the
            # "Other AI apps can search memory" step; 7.6.0 the "Files shared with another place", "Old upgrade
            # backups" and "Copies set aside by a move" steps.
            # tests/test_self_test_662.py keeps these two numbers in step with the window.
            result['ui_modules_ready'] = (window.projects_table.columnCount() == 6
                                          and len(window.finish_steps) == 17
                                          and not hooks_icon.isNull()
                                          and psutil.Process().pid > 0)
            # Exercise all selected integrations in the frozen bundle. Stop at
            # the install boundary: this probe must never install or approve.
            window.review()  # Surface packaging errors directly in the build log.
            starts = []
            window.start_install = lambda: starts.append(list(window.selected))
            window.next_button.click()
            result['setup_selection_ready'] = (starts == [[h.key for h in probe_hosts]]
                                                and not fixture.state_file.exists())
            window.close(); app.processEvents()
        result['ok'] = result['ok'] and result['ui_modules_ready'] and result['setup_selection_ready']
        if args.self_test_report:
            args.self_test_report.parent.mkdir(parents=True, exist_ok=True)
            args.self_test_report.write_text(json.dumps(result), encoding='utf-8')
        print(json.dumps(result)); return 0 if result['ok'] else 1
    if args.diagnostics:
        from pmsetup.engine import Engine
        print(Engine(loc).diagnostics()); return 0
    from PySide6.QtWidgets import QApplication, QMessageBox
    from PySide6.QtCore import QTimer
    from pmsetup.gui import SetupWindow
    hold_installer_mutex()
    app = QApplication(sys.argv[:1]); app.setApplicationName('Project Memory Setup'); app.setOrganizationName('Project Memory')
    linux_child_environment(after_qt=True)
    if loc.system == 'Linux':
        # Linux: no app bundle or program file gives the window its icon, so it gets the Project Memory one here.
        from PySide6.QtGui import QIcon
        icon = loc.bundle / 'assets/project-memory-icon.png'
        if icon.is_file():
            app.setWindowIcon(QIcon(str(icon)))
    from pmsetup.message_box import draw_our_own
    draw_our_own()                       # 8.3.0 (Mac): on macOS 27 the system's own message windows end the program
    from pmsetup.system import SetupError
    from pmsetup.guard import message
    def report(kind, value, trace):
        # Anything outside a button (timers, worker signals) also surfaces in the app.
        import traceback
        traceback.print_exception(kind, value, trace)
        try:QMessageBox.critical(None, 'Project Memory Setup', message(value))
        except Exception:pass
    sys.excepthook = report
    # 8.0.2 (Mac): macOS gives its folder permission to one copy of Setup at a time. A different copy that is open
    # is named and this one does not open; and every program Setup starts from here on knows which copy started it
    # (pmsetup/helper_guard.py).
    from pmsetup import helper_guard
    other = helper_guard.blocking_copy(loc)
    if other is not None:
        message, details = helper_guard.blocked_text(other)
        box = QMessageBox(QMessageBox.Warning, 'Project Memory Setup', message)
        box.setInformativeText(details)
        box.exec()
        return 0
    helper_guard.mark_children(loc)
    try:
        window = SetupWindow(loc)
        appearance = loc.bundle / 'assets/button-contrast.qss'
        if appearance.is_file():
            window.setStyleSheet(window.styleSheet() + '\n' + appearance.read_text(encoding='utf-8'))
    except SetupError as error:
        QMessageBox.critical(None,'Project Memory Setup',str(error)+'\n\n'+error.remedy)
        return 1
    window.show()
    if args.uninstall: window.choose_mode('uninstall')
    if args.page: window.open_page(args.page)
    if args.screenshot:
        def capture():
            args.screenshot.parent.mkdir(parents=True, exist_ok=True)
            window.grab().save(str(args.screenshot)); app.quit()
        QTimer.singleShot(700, capture)
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
