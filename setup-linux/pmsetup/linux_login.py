# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Linux: Project Memory's login items, for the current account only (no administrator password).

Where systemd runs the computer (almost every desktop Linux), an item is a user service in ~/.config/systemd/user,
wanted by the account's default target, so the account's own service manager starts it at the next login: the same
link `systemctl --user enable` makes. Elsewhere it is an XDG autostart entry in ~/.config/autostart, which the
desktop starts at login. An item is Setup's own only when its file carries Setup's marker line and names this
Setup's data folder; anything else is kept and reported, as on the Mac and Windows.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

from .system import atomic_write

MARKER = '# Project Memory Setup:'
DESKTOP_MARKER = 'X-Project-Memory-Setup='


def systemd_dir(loc):
    return Path(loc.home) / '.config/systemd/user'


def autostart_dir(loc):
    return Path(loc.home) / '.config/autostart'


def unit_path(loc, name):
    return systemd_dir(loc) / f'{name}.service'


def wants_path(loc, name):
    return systemd_dir(loc) / 'default.target.wants' / f'{name}.service'


def desktop_path(loc, name):
    return autostart_dir(loc) / f'{name}.desktop'


def uses_systemd(root='/'):
    """systemd runs this computer (its runtime folder exists) and its control program is installed."""
    return Path(root, 'run/systemd/system').is_dir() and shutil.which('systemctl') is not None


def systemd_quote(value):
    """One argument of a systemd command line: double-quoted, with systemd's own specials escaped."""
    text = str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$')
    return '"' + text + '"'


def systemd_environment(value):
    """One assignment of an Environment= line: double-quoted; $ is not special there (no variable expansion)."""
    text = str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%')
    return '"' + text + '"'


def systemd_value(value):
    """A plain unit value (a path in StandardOutput=append:): only % is special there."""
    return str(value).replace('%', '%%')


def desktop_quote(value):
    """One argument of an XDG desktop entry's Exec line. The Desktop Entry Specification's quoting (\\ before
    \\, ", ` and $ inside double quotes; %% for a percent sign), then its string escape on top (every backslash
    doubled), which a reader undoes first."""
    text = str(value)
    for char in ('\\', '"', '`', '$'):
        text = text.replace(char, '\\' + char)
    text = text.replace('%', '%%')
    return ('"' + text + '"').replace('\\', '\\\\')


def desktop_escape(value):
    """A string value of a desktop entry (Name=, Comment=): no line breaks."""
    return str(value).replace('\\', '\\\\').replace('\n', ' ').replace('\r', ' ').replace('\t', ' ')


def unit_text(name, purpose, argv, *, environment=None, restart=False, background=False, log=None):
    lines = [f'{MARKER} {purpose}', '# Setup writes and removes this file; the next Install / update rewrites it.',
             '[Unit]', f'Description={desktop_escape(purpose)}', '', '[Service]', 'Type=simple']
    for key, value in sorted((environment or {}).items()):
        lines.append('Environment=' + systemd_environment(f'{key}={value}'))
    lines.append('ExecStart=' + ' '.join(systemd_quote(part) for part in argv))
    if restart:
        lines += ['Restart=on-failure', 'RestartSec=60']
    if background:
        lines += ['Nice=10', 'IOSchedulingClass=idle']
    if log:
        lines += ['StandardOutput=append:' + systemd_value(log), 'StandardError=append:' + systemd_value(log)]
    else:
        lines += ['StandardOutput=null', 'StandardError=null']
    lines += ['', '[Install]', 'WantedBy=default.target', '']
    return '\n'.join(lines)


def desktop_text(name, purpose, argv, *, environment=None):
    command = ' '.join(desktop_quote(part) for part in argv)
    if environment:
        command = 'env ' + ' '.join(desktop_quote(f'{k}={v}') for k, v in sorted(environment.items())) + ' ' + command
    return '\n'.join(['[Desktop Entry]', 'Type=Application', f'Name={desktop_escape(purpose)}',
                      f'Comment={desktop_escape(purpose)}', f'Exec={command}', 'Terminal=false', 'NoDisplay=true',
                      'X-GNOME-Autostart-enabled=true', f'{DESKTOP_MARKER}{name}', '']) + '\n'


def _reload(runner=subprocess.run):
    """Best effort: tell a running user service manager about the change (the next login reads it anyway)."""
    try:
        runner(['systemctl', '--user', 'daemon-reload'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
               stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


def _text(path):
    try:
        return Path(path).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None


def ours(loc, path, mark):
    """Setup's own item: Setup's marker line and this Setup's data folder in the command it runs."""
    text = _text(path)
    if text is None or Path(path).is_symlink():
        return False
    data = str(loc.data)
    if Path(path).suffix == '.service':
        marked = text.startswith(MARKER) and any(line.startswith('ExecStart=') and
                                                 systemd_quote(data)[1:-1] in line for line in text.splitlines())
    else:
        marked = f'{DESKTOP_MARKER}{mark}' in text.splitlines() and any(
            line.startswith('Exec=') and desktop_quote(data)[1:-1] in line for line in text.splitlines())
    return marked


def current(loc, name):
    """Where Setup's item for `name` is now: the unit file, the autostart file, or None."""
    for path in (unit_path(loc, name), desktop_path(loc, name)):
        if path.exists() or path.is_symlink():
            return path
    return None


def write(loc, name, purpose, argv, *, environment=None, restart=False, background=False, log=None,
          systemd=None, runner=subprocess.run):
    """Make or refresh the login item. Returns {'status', 'kind', 'path', 'reused'} or, when another program's
    file sits where Setup's would go, {'status': 'conflict', 'path'}. Raises OSError when it cannot be written."""
    systemd = uses_systemd() if systemd is None else systemd
    if systemd:
        path, text = unit_path(loc, name), unit_text(name, purpose, argv, environment=environment, restart=restart,
                                                     background=background, log=log)
    else:
        path, text = desktop_path(loc, name), desktop_text(name, purpose, argv, environment=environment)
    if (path.exists() or path.is_symlink()) and not ours(loc, path, name):
        return {'status': 'conflict', 'path': str(path)}
    other = desktop_path(loc, name) if systemd else unit_path(loc, name)
    reused = _text(path) == text
    if not reused:
        atomic_write(path, text.encode('utf-8'))
        os.chmod(path, 0o644)
    if systemd:
        link = wants_path(loc, name)
        if not link.is_symlink() or os.readlink(link) != str(path):
            link.parent.mkdir(parents=True, exist_ok=True)
            if link.is_symlink():
                link.unlink()
            if not link.exists():
                link.symlink_to(path)
            reused = False
        if not reused:
            _reload(runner)
    # An item of the other kind left by an earlier Setup on this computer (systemd came or went) goes.
    if other.exists() and ours(loc, other, name):
        remove_file(loc, name, other, runner=runner)
    return {'status': 'configured', 'kind': 'systemd' if systemd else 'autostart', 'path': str(path),
            'reused': reused}


def remove_file(loc, name, path, *, runner=subprocess.run):
    path = Path(path)
    if path.suffix == '.service':
        link = wants_path(loc, name)
        if link.is_symlink() and os.readlink(link) == str(path):
            link.unlink()
    path.unlink()
    if path.suffix == '.service':
        _reload(runner)


def remove(loc, name, *, runner=subprocess.run):
    """Remove Setup's own item for `name`. Returns 'removed', 'none' or ('kept', path) when the file there is not
    Setup's. Raises OSError when it cannot be removed."""
    found = False
    for path in (unit_path(loc, name), desktop_path(loc, name)):
        if not (path.exists() or path.is_symlink()):
            continue
        if not ours(loc, path, name):
            return ('kept', str(path))
        remove_file(loc, name, path, runner=runner)
        found = True
    return 'removed' if found else 'none'
