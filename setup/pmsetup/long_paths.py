# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Windows long paths: read the machine setting, and turn it on with the person's consent.

Project Memory keeps its safe-save files in deep folders inside each project. Windows
refuses any file path longer than 260 characters (MAX_PATH) unless the machine allows
long paths: HKLM\\SYSTEM\\CurrentControlSet\\Control\\FileSystem, LongPathsEnabled = 1.
Windows ships with it off. The engine's Python runtime declares itself long-path aware,
so once the setting is on, every engine process started afterwards may use long paths.

Reading the setting needs no permission. Changing it needs an administrator, so Setup
asks Windows to run its own reg.exe elevated. Windows shows its consent prompt and the
person decides; Setup never stores or handles credentials. The setting is a documented
Microsoft switch (Python's installer offers the same one); it only lets programs that
declare long-path support use longer paths.
"""
from __future__ import annotations

import os
from pathlib import Path

from .system import SetupError

KEY = r"SYSTEM\CurrentControlSet\Control\FileSystem"
VALUE = "LongPathsEnabled"
ACTION = "long_paths"
ERROR_CANCELLED = 1223

OFF_MESSAGE = "Windows long file paths are off. Project Memory needs them on."
REMEDY = ("Choose Turn on long paths and click Yes when Windows asks. On a work computer without "
          "admin rights, ask IT to turn on \"Enable Win32 long paths\".")
# The window's own wording for this step: short, large and plain (see gui.build_progress).
TITLE = "One Windows setting needs turning on"
BODY = "Project Memory needs Windows' long file paths switched on. It takes one click."
HINT = "Windows will ask for permission. Click Yes."
WORK_NOTE = "Work computer without admin rights? Ask IT to turn on \"Enable Win32 long paths\"."
DECLINED = "Nothing changed: the Windows prompt was declined. Try again and click Yes."
STILL_OFF = "Long paths are still off. Your workplace may manage this setting: ask IT to turn on \"Enable Win32 long paths\"."


def enabled(*, registry=None) -> bool:
    """True when Windows allows long paths. Other systems have no such limit."""
    if registry is None:
        if os.name != "nt":
            return True
        import winreg as registry
    access = registry.KEY_READ | getattr(registry, "KEY_WOW64_64KEY", 0)
    try:
        with registry.OpenKey(registry.HKEY_LOCAL_MACHINE, KEY, 0, access) as key:
            value, kind = registry.QueryValueEx(key, VALUE)
    except FileNotFoundError:
        return False
    return kind == registry.REG_DWORD and value == 1


def require(*, registry=None) -> None:
    if not enabled(registry=registry):
        raise SetupError("LONG_PATHS_OFF", OFF_MESSAGE, REMEDY, action=ACTION)


def reg_exe() -> Path:
    """The system's own reg.exe by absolute path, never a PATH lookup."""
    return Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "reg.exe"


def arguments() -> str:
    return 'add "HKLM\\' + KEY + '" /v ' + VALUE + " /t REG_DWORD /d 1 /f"


def turn_on(hwnd=None, *, run_elevated=None, registry=None, timeout=300) -> bool:
    """Ask Windows to switch long paths on. Returns False when it was already on.

    Raises SetupError (action "long_paths") when the person declines the Windows prompt,
    when reg.exe fails, or when the setting is still off afterwards (for example a
    workplace policy that keeps it off).
    """
    if enabled(registry=registry):
        return False
    run_elevated = run_elevated or _run_elevated
    try:
        code = run_elevated(reg_exe(), arguments(), hwnd, timeout)
    except OSError as error:
        if getattr(error, "winerror", None) == ERROR_CANCELLED:
            raise SetupError("LONG_PATHS_DECLINED", DECLINED, REMEDY, action=ACTION) from error
        raise SetupError("LONG_PATHS_FAILED", "Windows could not turn on long paths: " + str(error),
                         REMEDY, action=ACTION) from error
    if code != 0 or not enabled(registry=registry):
        raise SetupError("LONG_PATHS_FAILED", STILL_OFF + " (Windows' change ended with code %s.)" % code,
                         REMEDY, action=ACTION)
    return True


def _run_elevated(executable, parameters, hwnd, timeout):  # pragma: no cover - Windows only
    """ShellExecuteExW with the "runas" verb: Windows' own consent prompt, no console window."""
    import ctypes
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                    ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    info = ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x40 | 0x100 | 0x400  # NOCLOSEPROCESS | NOASYNC | FLAG_NO_UI (Windows' own prompt still shows)
    info.hwnd = hwnd
    info.lpVerb = "runas"
    info.lpFile = str(executable)
    info.lpParameters = parameters
    info.nShow = 0  # SW_HIDE
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not info.hProcess:
        raise OSError("Windows did not start the change.")
    try:
        if kernel32.WaitForSingleObject(info.hProcess, int(timeout * 1000)) != 0:
            raise OSError("The change did not finish in time.")
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return code.value
    finally:
        kernel32.CloseHandle(info.hProcess)
