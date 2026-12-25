# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The Control panel icon on the desktop: double-clicking it opens the control panel in the browser.

It does what Setup's Control panel button does, with no Setup window and no Terminal window. The panel hands out
one-time links (control_panel.py), so a saved web link would stop working: the icon runs a small launcher instead, which
starts the installed release's panel with its private Python, or asks the running panel for a fresh link, and opens
that link in the browser.

- Mac: "Project Memory Control Panel.app" on the desktop, a small app with the Project Memory icon (it can also be
  dragged to the Dock). Its program runs <data>/bin/project-memory-control-panel.sh, which every Install / update
  rewrites for the installed release (as it does the watcher's launcher), so the app itself never names a version.
- Windows: "Project Memory Control Panel.lnk", a shortcut that runs the release's own pythonw (no console window). A
  shortcut has to name a program, so Install / update and Go back point it at the installed release, as they do the
  watcher's login item.
- Linux: "Project Memory Control Panel.desktop", a desktop entry on the desktop and the same entry in the apps menu
  (~/.local/share/applications). It runs <data>/bin/project-memory-control-panel.sh, which Install / update
  rewrites for the installed release, as on the Mac; that launcher also says what to do when the release's files
  are gone (with zenity or kdialog when the desktop has one). A desktop entry cannot carry its own program, so when
  Setup's whole data folder is gone the desktop shows its own "could not start" message instead.
- All three run <data>/bin/project-memory-control-panel.py, a few lines Install / update also rewrites: they load
  this module from the installed release and call launch().
- Setup puts the icon there when the person closes Setup with the box on the last page ticked, or later from What's
  left. It goes when the person removes it there, when Uninstall leaves no project and when Go back returns to a
  release without it. Setup only ever changes or removes its own icon: on a Mac an app with this bundle identifier
  whose program names this data folder, on Windows the shortcut whose fingerprint Setup recorded when it made it.
- Setup looks at the desktop only once the person has asked for the icon: on a Mac that folder is protected, and
  looking there would make macOS ask for access in the middle of an unrelated Install / update.
- A moved or missing install shows a plain message with what to do; when Project Memory is not set up, the message
  offers to open Setup.

launch() runs in the private Python, which has no Qt: this module imports only the standard library and Setup modules
that need nothing more.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

from . import VERSION
from .system import SetupError, atomic_write, digest, read_json, run, setup_lock, write_json

NAME = 'Project Memory Control Panel'
BUNDLE_ID = 'com.projectmemory.controlpanel'
SETUP_BUNDLE_ID = 'com.projectmemory.setup'
PROGRAM = 'project-memory-control-panel'            # the Mac app's program, in Contents/MacOS
BIN = 'bin'
SHELL_LAUNCHER = PROGRAM + '.sh'                    # Mac: names the installed release's Python
SCRIPT = PROGRAM + '.py'                            # both: loads this module from the installed release
WINDOWS_ICON = PROGRAM + '.ico'
LINUX_ICON = PROGRAM + '.png'
ICNS = 'project-memory-icon.icns'                   # in Setup's assets
ICO = 'project-memory-icon.ico'
PNG = 'project-memory-icon.png'
LINUX_ENTRY = PROGRAM + '.desktop'                  # Linux: the apps menu's copy, in ~/.local/share/applications
LINUX_MARKER = 'X-Project-Memory-Setup=' + PROGRAM
FIELD = 'desktop_icon'                              # Setup's record in installation.json
FORMAT = 1                                          # what the icon itself looks like; a higher one rewrites it
FIRST = '7.7.0'                                     # the first release with the icon
CHECKBOX = 'Put a Control panel icon on my desktop'
MISSING_EXIT = 3
WINDOWS_SETUP = 'Programs/Project Memory Setup/Project Memory Setup.exe'   # where Setup's installer puts it
MB_OK, MB_YESNO, MB_ICONWARNING, MB_SETFOREGROUND, MB_TOPMOST, IDYES = 0x0, 0x4, 0x30, 0x10000, 0x40000, 6

NOT_SET_UP = 'Project Memory is not set up on this computer. Open Project Memory Setup to set it up.'
MISSING = ("Project Memory's files were moved or are missing, so the control panel cannot open. Open Project Memory "
           'Setup and choose Install / update to put them back.')
UPDATING = ('Project Memory Setup is updating Project Memory. Double-click the icon again when it has finished. If '
            'Setup is not open, open it and choose Install / update.')
NO_BROWSER = 'The control panel started, but the browser did not open. Open Project Memory Setup and click Control panel.'
NO_SETUP = 'Project Memory Setup was not found on this computer. Download it again, open it and choose Install / update.'

# Mac: a plain message (osascript). The message comes first, then the buttons; the last button is the default. The
# buttons are put in a variable first: "count of (rest of argv)" written inline counts 0 (checked on macOS 15).
DIALOG_SCRIPT = ('on run argv', 'set choices to items 2 thru -1 of argv', 'activate',
                 f'set answer to display dialog (item 1 of argv) with title "{NAME}" buttons choices '
                 'default button (length of choices) with icon caution',
                 'return button returned of answer', 'end run')

# Windows: Setup makes the shortcut through Windows' own shortcut maker; the values come in as environment variables, so
# no path is ever pasted into the command.
SHORTCUT_SCRIPT = ("$ErrorActionPreference='Stop';"
                   "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:PM_SHORTCUT);"
                   "$s.TargetPath=$env:PM_TARGET;$s.Arguments=$env:PM_ARGUMENTS;$s.WorkingDirectory=$env:PM_FOLDER;"
                   "$s.IconLocation=$env:PM_ICON+',0';$s.Description=$env:PM_DESCRIPTION;$s.WindowStyle=1;$s.Save()")
# Reads an existing shortcut's program and arguments, for one Windows itself has rewritten: two lines of base64 of
# UTF-8, so a name with accents in a path never depends on the console's code page.
READ_SCRIPT = ("$ErrorActionPreference='Stop';"
               "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:PM_SHORTCUT);"
               "foreach($v in @($s.TargetPath,$s.Arguments)){"
               "[Console]::Out.WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$v)))}")


def _key(version):
    try:
        return tuple(int(part) for part in str(version).split('.'))
    except ValueError:
        return ()


def _now_ms():
    return int(time.time() * 1000)


# ---------------------------------------------------------------- where it goes
def _same_folder(a, b):
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except (OSError, ValueError):
        return False


def _windows_desktop():
    """Windows' Desktop folder as the system knows it (it can be moved, into OneDrive for example), or None."""
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [('Data1', ctypes.c_uint32), ('Data2', ctypes.c_uint16), ('Data3', ctypes.c_uint16),
                        ('Data4', ctypes.c_ubyte * 8)]

        key = uuid.UUID('B4BFCC3A-DB2C-424C-B029-7FE99A87C641')       # the Desktop known folder
        guid = GUID(key.fields[0], key.fields[1], key.fields[2], (ctypes.c_ubyte * 8).from_buffer_copy(key.bytes[8:]))
        found = ctypes.c_wchar_p()
        known = ctypes.windll.shell32.SHGetKnownFolderPath
        known.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
        known.restype = ctypes.c_long
        if known(ctypes.byref(guid), 0, None, ctypes.byref(found)) != 0:
            return None
        try:
            return found.value or None
        finally:
            ctypes.windll.ole32.CoTaskMemFree(found)
    except Exception:  # noqa: BLE001 - the home folder's Desktop is used instead
        return None


def _linux_desktop(home):
    """Linux: the desktop folder the account's XDG user folders name (it is translated on many systems, ~/Bureau
    for example), or None."""
    try:
        lines = (Path(home) / '.config/user-dirs.dirs').read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        name, _, value = line.strip().partition('=')
        if name == 'XDG_DESKTOP_DIR' and len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1]
            if value.startswith('$HOME/'):
                return Path(home) / value[len('$HOME/'):]
            if value.startswith('/'):
                return Path(value)
    return None


def desktop_folder(loc):
    """This account's desktop. Setup run for any other home (a test's) always uses <home>/Desktop, so a test never
    reaches the real desktop."""
    if loc.system == 'Windows' and _same_folder(loc.home, Path.home()):
        found = _windows_desktop()
        if found:
            return Path(found)
    if loc.system == 'Linux' and _same_folder(loc.home, Path.home()):
        found = _linux_desktop(loc.home)
        if found and found != Path(loc.home):
            return found
    return Path(loc.home) / 'Desktop'


def item_name(system):
    return NAME + ('.app' if system == 'Darwin' else '.desktop' if system == 'Linux' else '.lnk')


def menu_path(loc):
    """Linux: the apps menu's copy of the entry."""
    return Path(loc.home) / '.local/share/applications' / LINUX_ENTRY


def record(state):
    value = state.get(FIELD) if isinstance(state, dict) else None
    return value if isinstance(value, dict) else {}


def added(state):
    return record(state).get('state') == 'added'


def item_path(loc, state=None, desktop=None):
    """The icon's place: in the folder given (tests), else where Setup put it, else on this account's desktop. A
    recorded path counts only with the icon's own name, so a changed record never points Setup at another file."""
    if desktop is not None:
        return Path(desktop) / item_name(loc.system)
    path = record(state).get('path')
    if isinstance(path, str) and path and Path(path).name == item_name(loc.system):
        return Path(path)
    return desktop_folder(loc) / item_name(loc.system)


def script_path(loc):
    return Path(loc.data) / BIN / SCRIPT


def shell_path(loc):
    return Path(loc.data) / BIN / SHELL_LAUNCHER


# ---------------------------------------------------------------- what Setup writes
def bootstrap(loc, release=None):
    """<data>/bin/project-memory-control-panel.py: loads this module from the installed release and runs launch().
    When that release's files are gone it exits with MISSING_EXIT (on Windows after saying so, since no Mac app is
    there to do it)."""
    release = Path(release) if release is not None else loc.release
    return (f'"""{NAME}: opens the control panel in the browser.\n\n'
            f'Made by Project Memory Setup {VERSION}. Install / update rewrites this file, so the icon on the desktop\n'
            'keeps starting the installed release. It runs that release\'s own code and reads no memory.\n"""\n'
            'import sys\n\n'
            f'APP = {str(release / "app")!r}\n'
            f'DATA = {str(loc.data)!r}\n'
            'try:\n'
            '    sys.path.insert(0, APP)\n'
            '    from pmsetup.desktop_icon import launch\n'
            'except Exception:\n'
            "    if sys.platform == 'win32':\n"
            '        import ctypes\n'
            f'        ctypes.windll.user32.MessageBoxW(None, {MISSING!r}, {NAME!r}, '
            f'{MB_OK | MB_ICONWARNING | MB_SETFOREGROUND | MB_TOPMOST:#x})\n'
            f'    sys.exit({MISSING_EXIT})\n'
            "sys.exit(launch(['--data', DATA] + sys.argv[1:]))\n").encode('utf-8')


def shell_launcher(loc, release=None):
    """Mac: <data>/bin/project-memory-control-panel.sh, the one file that names a version; the app runs it."""
    release = Path(release) if release is not None else loc.release
    return ('#!/bin/sh\n'
            f'# Project Memory Setup {VERSION}: the {NAME} launcher (it opens the control panel in the browser).\n'
            '# Install / update rewrites this file, so the icon on the desktop keeps starting the installed release.\n'
            'exec ' + ' '.join(shlex.quote(str(part)) for part in
                               (release / 'python/bin/python3', '-I', '-B', script_path(loc))) + ' "$@"\n').encode()


def linux_launcher(loc, release=None):
    """Linux: <data>/bin/project-memory-control-panel.sh, which the desktop entry runs. It names the installed release
    (Install / update rewrites it) and, when that release's files are gone, says so instead of failing silently."""
    release = Path(release) if release is not None else loc.release
    title = shlex.quote(NAME)
    return ('#!/bin/sh\n'
            f'# Project Memory Setup {VERSION}: the {NAME} launcher (it opens the control panel in the browser).\n'
            '# Install / update rewrites this file, so the icon on the desktop keeps starting the installed release.\n'
            f'python={shlex.quote(str(release / "python/bin/python3"))}\n'
            f'script={shlex.quote(str(script_path(loc)))}\n'
            'if [ -x "$python" ] && [ -f "$script" ]; then\n'
            '  exec "$python" -I -B "$script" "$@"\n'
            'fi\n'
            f'message={shlex.quote(MISSING)}\n'
            'if command -v zenity >/dev/null 2>&1; then\n'
            f'  zenity --warning --no-markup --title={title} --text="$message" >/dev/null 2>&1\n'
            'elif command -v kdialog >/dev/null 2>&1; then\n'
            f'  kdialog --title {title} --sorry "$message" >/dev/null 2>&1\n'
            'elif command -v notify-send >/dev/null 2>&1; then\n'
            f'  notify-send {title} "$message" >/dev/null 2>&1\n'
            'else\n'
            '  echo "$message" >&2\n'
            'fi\n'
            'exit 0\n').encode()


def linux_entry(loc):
    """Linux: the desktop entry (on the desktop and in the apps menu). It never names a version."""
    from .linux_login import desktop_quote
    return ('[Desktop Entry]\n'
            'Type=Application\n'
            'Version=1.0\n'
            f'Name={NAME}\n'
            'Comment=Opens the Project Memory control panel in your browser\n'
            f'Exec=/bin/sh {desktop_quote(shell_path(loc))}\n'
            f'Icon={Path(loc.data) / BIN / LINUX_ICON}\n'
            'Terminal=false\n'
            'StartupNotify=false\n'
            'Categories=Utility;\n'
            f'{LINUX_MARKER}\n').encode('utf-8')


def data_line(loc):
    return 'data=' + shlex.quote(str(loc.data))


def mac_program(loc, setup_app=None):
    """The Mac app's program. It never names a version: it runs the launcher in Setup's data folder. When Project
    Memory is not set up, or that launcher cannot start its release, it says so (osascript) and can open Setup."""
    script = ' '.join('-e ' + shlex.quote(line) for line in DIALOG_SCRIPT)
    return ('#!/bin/sh\n'
            f'# {NAME}: opens the Project Memory control panel in the browser. Made by Project Memory Setup.\n'
            '# It runs the launcher Setup keeps up to date in its data folder, so it never names a version. When\n'
            '# Project Memory is not set up, or its files were moved or are missing, it says what to do.\n'
            f'{data_line(loc)}\n'
            f'setup={shlex.quote(str(setup_app or ""))}\n'
            f'launcher="$data/{BIN}/{SHELL_LAUNCHER}"\n'
            '\n'
            'tell() {\n'
            f'  /usr/bin/osascript {script} "$@" 2>/dev/null\n'
            '}\n'
            '\n'
            'open_setup() {\n'
            '  if [ -n "$setup" ] && [ -d "$setup" ] && /usr/bin/open "$setup" 2>/dev/null; then return 0; fi\n'
            f'  /usr/bin/open -b {SETUP_BUNDLE_ID} 2>/dev/null\n'
            '}\n'
            '\n'
            'if [ -f "$data/installation.json" ] && [ -f "$launcher" ]; then\n'
            '  /bin/sh "$launcher" && exit 0\n'
            f'  message={shlex.quote(MISSING)}\n'
            'else\n'
            f'  message={shlex.quote(NOT_SET_UP)}\n'
            'fi\n'
            'if [ "$(tell "$message" "Close" "Open Setup")" = "Open Setup" ]; then\n'
            f'  open_setup || tell {shlex.quote(NO_SETUP)} "OK" >/dev/null\n'
            'fi\n'
            'exit 0\n').encode()


def info_plist():
    # LSUIElement: the app opens the browser and quits within a second or two, so no Dock icon bounces meanwhile.
    return {'CFBundleDevelopmentRegion': 'en', 'CFBundleDisplayName': NAME, 'CFBundleExecutable': PROGRAM,
            'CFBundleIconFile': ICNS, 'CFBundleIdentifier': BUNDLE_ID, 'CFBundleInfoDictionaryVersion': '6.0',
            'CFBundleName': NAME, 'CFBundlePackageType': 'APPL', 'CFBundleShortVersionString': f'{FORMAT}.0',
            'CFBundleVersion': str(FORMAT), 'LSMinimumSystemVersion': '14.0', 'LSUIElement': True,
            'NSHumanReadableCopyright': 'Made by Project Memory Setup'}


def _setup_app(loc):
    """The running Setup app on a Mac (the icon's first choice for Open Setup), or None."""
    if loc.system != 'Darwin' or not getattr(sys, 'frozen', False):
        return None
    program = Path(sys.executable).resolve()
    return next((str(parent) for parent in program.parents if parent.suffix == '.app'), None)


def shortcut_fields(loc, release=None):
    release = Path(release) if release is not None else loc.release
    return {'target': str(release / 'python' / 'pythonw.exe'),
            'arguments': subprocess.list2cmdline(['-I', '-B', str(script_path(loc))]),
            'folder': str(loc.data), 'icon': str(Path(loc.data) / BIN / WINDOWS_ICON),
            'description': 'Opens the Project Memory control panel in your browser'}


def write_launcher(loc, release=None):
    """The launcher files in <data>/bin for `release` (default: this one): Install / update and Go back."""
    atomic_write(script_path(loc), bootstrap(loc, release))
    if loc.system == 'Darwin':
        atomic_write(shell_path(loc), shell_launcher(loc, release))
        os.chmod(shell_path(loc), 0o755)
    elif loc.system == 'Linux':
        atomic_write(shell_path(loc), linux_launcher(loc, release))
        os.chmod(shell_path(loc), 0o755)
        icon = Path(loc.bundle) / 'assets' / PNG
        if icon.is_file():
            atomic_write(Path(loc.data) / BIN / LINUX_ICON, icon.read_bytes())
            os.chmod(Path(loc.data) / BIN / LINUX_ICON, 0o644)
    else:
        icon = Path(loc.bundle) / 'assets' / ICO
        if icon.is_file():
            atomic_write(Path(loc.data) / BIN / WINDOWS_ICON, icon.read_bytes())


def _remove_launcher(loc):
    for path in (script_path(loc), shell_path(loc), Path(loc.data) / BIN / WINDOWS_ICON,
                 Path(loc.data) / BIN / LINUX_ICON):
        if path.is_file() and not path.is_symlink():
            path.unlink()


def _write_mac_app(loc, target):
    """The app is built beside its place under a hidden name, then renamed into place in one step."""
    folder = target.parent
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / f'.{PROGRAM}-{os.getpid()}-{_now_ms()}.app'
    try:
        contents = temporary / 'Contents'
        (contents / 'MacOS').mkdir(parents=True)
        (contents / 'Resources').mkdir()
        (contents / 'Info.plist').write_bytes(plistlib.dumps(info_plist()))
        (contents / 'PkgInfo').write_bytes(b'APPL????')
        program = contents / 'MacOS' / PROGRAM
        program.write_bytes(mac_program(loc, _setup_app(loc)))
        os.chmod(program, 0o755)
        icon = Path(loc.bundle) / 'assets' / ICNS
        if icon.is_file():
            shutil.copyfile(icon, contents / 'Resources' / ICNS)
        if target.exists():
            _remove_app(target)             # Setup's own earlier one: the caller checked
        os.rename(temporary, target)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)


def _remove_app(app):
    if app.is_symlink() or not app.is_dir():
        raise OSError(f'{app.name} is not an app folder')
    shutil.rmtree(app)


def _linux_ours(loc, path):
    """Linux: an entry with Setup's marker line that runs this data folder's launcher."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        return False
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    from .linux_login import desktop_quote
    return LINUX_MARKER in lines and f'Exec=/bin/sh {desktop_quote(shell_path(loc))}' in lines


def _trust(target, runner=None):
    """GNOME starts a desktop entry on the desktop only once it is marked trusted (other desktops go by the file's
    run permission, set beside this). Best effort: without it the person chooses Allow Launching once."""
    if not shutil.which('gio'):
        return False
    try:
        out = (runner or run)(['gio', 'set', '-t', 'string', str(target), 'metadata::trusted', 'true'], timeout=15)
        return out.returncode == 0
    except SetupError:
        return False


def _write_linux_entries(loc, target, *, runner=None):
    """Linux: the entry on the desktop and in the apps menu (each only where it is absent or Setup's own)."""
    text = linux_entry(loc)
    for path, trusted in ((Path(target), True), (menu_path(loc), False)):
        if (path.exists() or path.is_symlink()) and not _linux_ours(loc, path):
            if trusted:
                raise OSError(f'{path.name} is not Setup\'s')
            continue                       # the apps menu's slot is someone else's: only the desktop gets it
        if not path.exists() or path.read_bytes() != text:
            atomic_write(path, text)
        os.chmod(path, 0o755)
        if trusted:
            _trust(path, runner)


def _remove_linux_menu(loc):
    menu = menu_path(loc)
    if _linux_ours(loc, menu):
        menu.unlink()


def _write_shortcut(loc, target, *, runner=None, release=None):
    """Windows' own shortcut maker writes it in Setup's data folder, then it moves onto the desktop. Returns the
    record's fields with the shortcut's fingerprint."""
    fields = shortcut_fields(loc, release)
    pending = Path(loc.data) / BIN / ('pending ' + item_name('Windows'))
    pending.parent.mkdir(parents=True, exist_ok=True)
    if pending.exists():
        pending.unlink()
    env = dict(os.environ, PM_SHORTCUT=str(pending), PM_TARGET=fields['target'], PM_ARGUMENTS=fields['arguments'],
               PM_FOLDER=fields['folder'], PM_ICON=fields['icon'], PM_DESCRIPTION=fields['description'])
    out = (runner or run)(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                           '-Command', SHORTCUT_SCRIPT], timeout=60, env=env)
    if out.returncode != 0 or not pending.is_file():
        raise SetupError('DESKTOP_ICON_FAILED', 'Windows did not make the desktop shortcut.',
                         'Try again. If it happens again, open Diagnostics and keep the report.')
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(pending, target)
    except OSError:                         # another drive (a desktop moved into OneDrive, for example)
        shutil.copyfile(pending, target)
        pending.unlink()
    return {**fields, 'sha256': digest(target)}


def _read_shortcut(path, runner=None):
    """(program, arguments) of an existing shortcut, read by Windows' own shortcut reader, or None."""
    try:
        out = (runner or run)(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                               '-Command', READ_SCRIPT], timeout=60, env=dict(os.environ, PM_SHORTCUT=str(path)))
    except SetupError:
        return None
    lines = (out.stdout or '').splitlines()
    if out.returncode != 0 or len(lines) < 2:
        return None
    try:
        import base64
        return tuple(base64.b64decode(line.strip(), validate=True).decode('utf-8') for line in lines[:2])
    except ValueError:                      # binascii.Error and UnicodeDecodeError are ValueErrors
        return None


# ---------------------------------------------------------------- Setup's side
def ours(loc, state, target, *, runner=None):
    """Setup's own icon: on a Mac an app with this bundle identifier whose program names this data folder; on Windows
    the shortcut Setup recorded: unchanged since (its fingerprint), or, when Windows itself has rewritten the file,
    still running the program and arguments Setup gave it. A shortcut the person changed is never taken as Setup's."""
    target = Path(target)
    if target.is_symlink():
        return False
    if loc.system == 'Linux':
        return _linux_ours(loc, target)
    if loc.system == 'Darwin':
        try:
            info = plistlib.loads((target / 'Contents/Info.plist').read_bytes())
            program = (target / 'Contents/MacOS' / PROGRAM).read_text(encoding='utf-8')
        except Exception:  # noqa: BLE001 - unreadable is never taken as Setup's
            return False
        return (isinstance(info, dict) and info.get('CFBundleIdentifier') == BUNDLE_ID
                and data_line(loc) in program.splitlines())
    entry = record(state)
    fingerprint = entry.get('sha256')
    try:
        if not isinstance(fingerprint, str) or not target.is_file():
            return False
        if digest(target) == fingerprint:
            return True
    except OSError:
        return False
    seen = _read_shortcut(target, runner)
    return (seen is not None and isinstance(entry.get('target'), str) and seen[0].casefold() == entry['target'].casefold()
            and seen[1] == entry.get('arguments'))


def status(loc, state, desktop=None, *, runner=None):
    """{'state': 'present' | 'absent' | 'not_ours' | 'unavailable', 'path', 'declined'} for What's left. The desktop
    is looked at only when Setup put an icon there (see the module's note); 'unavailable' when the control panel is
    not installed, so there is nothing for an icon to open."""
    from . import control_panel
    try:
        control_panel.command(loc)
    except SetupError:
        return {'state': 'unavailable'}
    target = item_path(loc, state, desktop)
    out = {'path': str(target), 'declined': record(state).get('state') == 'declined', 'state': 'absent'}
    if added(state) and (target.exists() or target.is_symlink()):
        out['state'] = 'present' if ours(loc, state, target, runner=runner) else 'not_ours'
    return out


def create(loc, state, desktop=None, *, runner=None):
    """Put the icon on the desktop with its launcher. Changes state; returns a line. Raises SetupError saying what
    to do when it cannot."""
    from . import control_panel
    control_panel.command(loc)              # the icon opens the control panel, which comes with the installed release
    target = item_path(loc, state, desktop)
    present = target.exists() or target.is_symlink()
    if present and not ours(loc, state, target, runner=runner):
        raise SetupError('DESKTOP_ICON_TAKEN', f'There is already something called {NAME} on your desktop, so Setup '
                         'left it as it is.', 'Rename it or move it off the desktop, then try again.')
    try:
        write_launcher(loc)
        if loc.system == 'Darwin':
            if not present:
                _write_mac_app(loc, target)
            entry = {'kind': 'mac_app', 'launcher': str(shell_path(loc))}
        elif loc.system == 'Linux':
            _write_linux_entries(loc, target, runner=runner)
            entry = {'kind': 'linux_desktop_entry', 'launcher': str(shell_path(loc)), 'menu': str(menu_path(loc))}
        else:
            entry = {'kind': 'windows_shortcut', **_write_shortcut(loc, target, runner=runner)}
    except PermissionError as error:
        where = ('macOS did not allow it. In System Settings, Privacy & Security, Files and Folders, let Project '
                 'Memory Setup use the Desktop folder, then try again.' if loc.system == 'Darwin' else
                 'Your account cannot write to the desktop folder. Check its permissions, then try again.'
                 if loc.system == 'Linux' else
                 'Windows did not allow it (a security setting can protect the desktop). Allow Project Memory Setup '
                 'there, then try again.')
        raise SetupError('DESKTOP_ICON_DENIED', 'Setup could not put the icon on your desktop.', where) from error
    except OSError as error:
        raise SetupError('DESKTOP_ICON_FAILED', f'Setup could not put the icon on your desktop ({error}).',
                         'Try again. If it happens again, open Diagnostics and keep the report.') from error
    state[FIELD] = {'state': 'added', 'path': str(target), 'format': FORMAT, 'version': VERSION,
                    'added_ms': _now_ms(), **entry}
    return f'{NAME} is on your desktop: double-click it to open the control panel.'


def remove(loc, state, desktop=None, *, declined=False, runner=None):
    """Take Setup's own icon off the desktop and its launcher out of the data folder. Changes state (the record goes,
    or says the person declined); returns a line for the report, or None when there was nothing to remove. Never
    raises."""
    had = added(state)
    removed = False
    if had or desktop is not None:
        target = item_path(loc, state, desktop)
        try:
            if target.exists() or target.is_symlink():
                if not ours(loc, state, target, runner=runner):
                    return (f'Kept {target.name} on the desktop: Setup did not make it, or it was changed since. '
                            'Remove it yourself if you do not need it.')
                if loc.system == 'Darwin':
                    _remove_app(target)
                else:
                    target.unlink()
                removed = True
            if loc.system == 'Linux':
                _remove_linux_menu(loc)
        except OSError as error:
            return f'The Control panel icon could not be taken off the desktop ({error}). Remove it yourself if you do not need it.'
    try:
        _remove_launcher(loc)
    except OSError:
        pass                                # an unused launcher does nothing
    if declined:
        state[FIELD] = {'state': 'declined', 'at_ms': _now_ms()}
    elif FIELD in state:
        state.pop(FIELD)
    return 'Removed the Control panel icon from the desktop.' if removed else None


def refresh(loc, state, desktop=None, *, runner=None):
    """Install / update: an icon Setup put on the desktop keeps starting the installed release (its launcher, and on
    Windows the shortcut, now name this release). An icon the person removed is not put back: Setup notes that they
    declined it. Never raises: a problem is a note in the record, never a failed Install / update."""
    entry = record(state)
    if entry.get('state') != 'added':
        return None
    target = item_path(loc, state, desktop)
    try:
        if not (target.exists() or target.is_symlink()):
            state[FIELD] = {'state': 'declined', 'at_ms': _now_ms(), 'why': 'removed_outside_setup'}
            _remove_launcher(loc)
            return state[FIELD]
        if not ours(loc, state, target, runner=runner):
            entry['note'] = 'changed_outside_setup'
            return entry
        write_launcher(loc)
        if loc.system == 'Darwin':
            if int(entry.get('format') or 0) < FORMAT:
                _write_mac_app(loc, target)
        elif loc.system == 'Linux':
            _write_linux_entries(loc, target, runner=runner)
        else:
            entry['sha256'] = digest(target)        # Windows may have rewritten the file; what it runs is unchanged
            fields = shortcut_fields(loc)
            if any(entry.get(name) != fields[name] for name in ('target', 'arguments', 'folder', 'icon')):
                entry.update(_write_shortcut(loc, target, runner=runner))
        entry.update(format=FORMAT, version=VERSION)
        entry.pop('note', None)
    except Exception as error:  # noqa: BLE001
        entry['note'] = type(error).__name__[:64]
    return entry


def repoint(loc, state, release, target, desktop=None, *, runner=None):
    """Go back: a release without the icon (before FIRST) takes it off the desktop; a later one gets the launcher (and
    on Windows the shortcut) for the earlier release. Never raises; returns a line or None."""
    if not added(state):
        return None
    if _key(target) < _key(FIRST):
        line = remove(loc, state, desktop, runner=runner)
        return line[:-1] + f' (Project Memory {target} does not have it).' if line and line.startswith('Removed') else line
    where = item_path(loc, state, desktop)
    try:
        if not ours(loc, state, where, runner=runner):
            return None
        write_launcher(loc, release)
        if loc.system == 'Windows':
            record(state).update(_write_shortcut(loc, where, runner=runner, release=release))
    except Exception as error:  # noqa: BLE001
        return f'The Control panel icon may still start the newer version ({type(error).__name__}).'
    return None


def put_on_desktop(loc, desktop=None, *, runner=None):
    """The person asked for the icon (the box on the last page, or What's left): with Setup's lock, on fresh state."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        line = create(loc, state, desktop, runner=runner)
        write_json(loc.state_file, state)
    return line


def take_off_desktop(loc, desktop=None):
    """The person removed the icon (What's left). Returns (removed, line)."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        line = remove(loc, state, desktop, declined=True)
        write_json(loc.state_file, state)
    return line is not None and line.startswith('Removed'), line


def remember_declined(loc):
    """The person closed Setup with the box unticked: next time it is offered unticked."""
    with setup_lock(loc.data):
        state = read_json(loc.state_file)
        if added(state) or record(state).get('state') == 'declined':
            return
        state[FIELD] = {'state': 'declined', 'at_ms': _now_ms()}
        write_json(loc.state_file, state)


def finish_status(st, system):
    """What's left's row for the icon: never a step left to do, so it never holds back "All done"."""
    if st.get('state') == 'present':
        return {'state': 'info', 'title': 'Control panel icon on your desktop', 'buttons': ['remove'],
                'detail': 'Double-click Project Memory Control Panel on your desktop to open the control panel without '
                          'opening Setup.' + (' You can also drag it to the Dock.' if system == 'Darwin' else
                                              ' It is also in your apps menu.' if system == 'Linux' else '')}
    if st.get('state') == 'not_ours':
        return {'state': 'info', 'title': 'Control panel icon', 'buttons': [],
                'detail': f'Something called {NAME} is on your desktop that Setup did not make, or it was changed '
                          'since, so Setup leaves it as it is.'}
    return {'state': 'info', 'title': 'Control panel icon', 'buttons': ['add'],
            'detail': 'An icon on your desktop opens the control panel with a double-click, without opening Setup.'}


# ---------------------------------------------------------------- the icon's side (the private Python)
def _installed(data, system):
    """(problem, state, where): problem is None, or (message, offer_setup); where names the installed release's
    panel and Python for control_panel.start."""
    try:
        state = json.loads((Path(data) / 'installation.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return (NOT_SET_UP, True), None, None
    except (OSError, ValueError):
        return (MISSING, True), None, None
    version = state.get('product_version') if isinstance(state, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r'\d+\.\d+\.\d+', version):
        return (NOT_SET_UP, True), (state if isinstance(state, dict) else None), None
    release = Path(data) / 'releases' / version
    where = SimpleNamespace(data=Path(data), release=release,
                            interpreter=release / 'python' / ('python.exe' if system == 'Windows' else 'bin/python3'))
    if (release / 'app' / 'panel.py').is_file() and where.interpreter.is_file():
        return None, state, where
    operation = state.get('operation') if isinstance(state.get('operation'), dict) else {}
    return ((UPDATING, True) if operation.get('state') == 'running' else (MISSING, True)), state, None


def _linux_tell(message, offer, *, which=shutil.which, runner=subprocess.run):
    """Linux: zenity (GNOME and most others) or kdialog (KDE), else a notification; True when the person chose to
    open Setup."""
    question = message + '\n\nOpen Project Memory Setup now?'
    if which('zenity'):
        command = (['zenity', '--question', '--no-markup', '--title', NAME, '--text', question, '--ok-label',
                    'Open Setup', '--cancel-label', 'Close'] if offer else
                   ['zenity', '--warning', '--no-markup', '--title', NAME, '--text', message])
    elif which('kdialog'):
        command = (['kdialog', '--title', NAME, '--yesno', question, '--yes-label', 'Open Setup', '--no-label', 'Close']
                   if offer else ['kdialog', '--title', NAME, '--sorry', message])
    elif which('notify-send'):
        command, offer = ['notify-send', NAME, message], False
    else:
        print(message, file=sys.stderr)
        return False
    try:
        out = runner(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     timeout=3600)
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(offer) and out.returncode == 0


def _tell(system, message, offer):
    """A plain message; True when the person chose to open Setup."""
    if system == 'Linux':
        return _linux_tell(message, offer)
    if system == 'Windows':
        import ctypes
        flags = (MB_YESNO if offer else MB_OK) | MB_ICONWARNING | MB_SETFOREGROUND | MB_TOPMOST
        text = message + ('\n\nOpen Project Memory Setup now?' if offer else '')
        return ctypes.windll.user32.MessageBoxW(None, text, NAME, flags) == IDYES
    buttons = ['Close', 'Open Setup'] if offer else ['OK']
    command = ['/usr/bin/osascript']
    for line in DIALOG_SCRIPT:
        command += ['-e', line]
    try:
        out = subprocess.run(command + [message, *buttons], capture_output=True, text=True, timeout=3600)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.stdout.strip() == 'Open Setup'


def _linux_open(target, *, which=shutil.which, popen=subprocess.Popen, wait_s=5.0):
    """Linux: open a link or a folder with the desktop's own opener (xdg-open), else Python's browser list. xdg-open
    can stay until a browser it started closes, so it is not waited for past a few seconds: still running then means
    it is opening."""
    if which('xdg-open'):
        try:
            process = popen(['xdg-open', str(target)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            process = None
        if process is not None:
            try:
                return process.wait(timeout=wait_s) == 0
            except subprocess.TimeoutExpired:
                return True
    try:
        import webbrowser
        return bool(webbrowser.open(str(target)))
    except Exception:  # noqa: BLE001 - no browser at all
        return False


def _open_link(system, url):
    if system == 'Linux':
        return _linux_open(url)
    try:
        if system == 'Windows':
            os.startfile(url)  # noqa: S606 - a checked 127.0.0.1 link (control_panel.link_ok)
            return True
        return subprocess.run(['/usr/bin/open', url], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _open_setup(system, state):
    """Open the copy of Setup that installed this release, else any copy the system knows. True when one opened."""
    copy = state.get('setup_copy') if isinstance(state, dict) else None
    path = copy.get('path') if isinstance(copy, dict) and isinstance(copy.get('path'), str) else ''
    if system == 'Darwin':
        tries = ([['/usr/bin/open', path]] if path.endswith('.app') and Path(path).is_dir() else [])
        for command in tries + [['/usr/bin/open', '-b', SETUP_BUNDLE_ID]]:
            try:
                if subprocess.run(command, capture_output=True, timeout=30).returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                continue
        return False
    if system == 'Linux':
        # The copy of Setup that installed this release (its program, as running_copy names it).
        if path and Path(path).is_file() and os.access(path, os.X_OK):
            try:
                subprocess.Popen([path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
                return True
            except OSError:
                return False
        return False
    candidates = [path] if path.lower().endswith('.exe') else []
    if os.environ.get('LOCALAPPDATA'):
        candidates.append(str(Path(os.environ['LOCALAPPDATA']) / WINDOWS_SETUP))
    for candidate in candidates:
        if Path(candidate).is_file():
            try:
                os.startfile(candidate)  # noqa: S606 - Setup's own program
                return True
            except OSError:
                continue
    return False


def _print_line(value):
    print(json.dumps(value), flush=True)
    return True


def launch(argv=None, *, start=None, opener=None, tell=None, open_setup=None, system=None):
    """The icon's double-click: open the control panel in the browser, or say plainly what to do. Returns 0 once it
    was handled (a message shown counts), so the Mac app adds its own message only when this could not run at all.
    --print prints the link or the message as JSON lines instead (nothing is shown or opened)."""
    import argparse
    parser = argparse.ArgumentParser(prog=PROGRAM)
    parser.add_argument('--data', required=True)
    parser.add_argument('--print', action='store_true', dest='print_only')
    args = parser.parse_args(argv)
    system = system or ('Windows' if os.name == 'nt' else 'Darwin' if sys.platform == 'darwin' else 'Linux')
    if args.print_only:
        tell = tell or (lambda message, offer: not _print_line({'ok': False, 'message': message, 'offer_setup': offer}))
        opener = opener or (lambda url: _print_line({'ok': True, 'url': url}))
    tell = tell or (lambda message, offer: _tell(system, message, offer))
    opener = opener or (lambda url: _open_link(system, url))
    open_setup = open_setup or _open_setup
    state = None
    try:
        problem, state, where = _installed(Path(args.data), system)
        if problem is None:
            from . import control_panel
            try:
                url = (start or control_panel.start)(where)
            except SetupError as error:
                problem = (str(error) + ('\n\n' + error.remedy if error.remedy else ''), True)
            else:
                if opener(url):
                    return 0
                problem = (NO_BROWSER, True)
    except Exception as error:  # noqa: BLE001 - a double-click is never silent
        problem = ('The control panel did not open (' + type(error).__name__ + '). Open Project Memory Setup and click '
                   'Control panel.', True)
    message, offer = problem
    if tell(message, offer) and offer and not open_setup(system, state):
        tell(NO_SETUP, False)
    return 0
