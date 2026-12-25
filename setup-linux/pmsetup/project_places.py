# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.3.0: where to keep projects.

New people are told once, on Setup's first page: keep each project in its own folder inside one Projects folder in the
home folder (~/Projects on a Mac, C:\\Users\\<you>\\Projects on Windows). Setup makes that folder only when they click
Create it, and Add a project folder… starts there. A project in a risky place gets one plain line saying why, with Move
offered (Move tab); nothing moves by itself, and people already using Project Memory keep their folders.

Risky: outside the home folder (on Windows a folder straight under C:\\ inherits grants that let every user of the PC
read or change it, W23), in a folder a sync service keeps (iCloud Drive, OneDrive, Dropbox, Google Drive, Box: a
half-written database can be synced, or moved off the disk to save space), or on an external or network drive.
Folder names only: nothing is opened.
"""
from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath

FOLDER = 'Projects'
SYNC_NAMES = ('onedrive', 'dropbox', 'google drive', 'googledrive', 'box', 'icloud drive', 'icloud', 'mega', 'pcloud',
              'sync.com', 'tresorit')


def recommended(home, system):
    """The Projects folder Setup recommends for this person."""
    return Path(home) / FOLDER


def recommendation(home, system):
    shown = (f'C:\\Users\\{Path(home).name}\\{FOLDER}' if system == 'Windows' else f'/Users/{Path(home).name}/{FOLDER}'
             if system == 'Darwin' else str(recommended(home, system)))
    return (f'Keep each project in its own folder inside one Projects folder in your home folder: {shown}. Project Memory '
            'works best there: no app has to ask for access to it, and no sync service copies a memory while it is '
            'being written.')


def create(home, system):
    """Make the recommended folder (only on the person's click). Returns (path, made_now)."""
    path = recommended(home, system)
    if path.is_dir():
        return path, False
    path.mkdir(mode=0o700 if system != 'Windows' else 0o777)
    return path, True


def start_folder(home, system):
    """Where Add a project folder… opens: the Projects folder when there is one, else the home folder."""
    path = recommended(home, system)
    return path if path.is_dir() else Path(home)


def _inside(path, folder):
    a, b = os.path.normcase(os.path.abspath(str(path))), os.path.normcase(os.path.abspath(str(folder)))
    return a == b or a.startswith(b.rstrip('\\/') + os.sep)


def _windows_parts(path):
    return [p.casefold() for p in PureWindowsPath(str(path)).parts]


def risk(path, home, system, *, icloud_desktop=None):
    """One plain reason this folder is a risky place for a project's memory, or None.
    icloud_desktop: whether iCloud keeps Desktop and Documents (Mac); found from the folders when not given."""
    path, home = Path(path), Path(home)
    text = str(path)
    if text.startswith(('\\\\', '//')):
        return 'It is on a network drive. A memory must be on this computer: use Move to bring it to your Projects folder.'
    if system == 'Darwin' and text.startswith('/Volumes/'):
        return ('It is on an external or network drive. When the drive is not connected, its memory cannot be used: '
                'Move can bring it to your Projects folder.')
    if system == 'Linux' and text.startswith(('/media/', '/mnt/', '/run/media/')):
        return ('It is on an external or network drive. When the drive is not connected, its memory cannot be used: '
                'Move can bring it to your Projects folder.')
    if system == 'Windows':
        drive, home_drive = PureWindowsPath(text).drive.casefold(), PureWindowsPath(str(home)).drive.casefold()
        if drive and home_drive and drive != home_drive:
            return ('It is on another drive. If that drive is external or shared, its memory may not always be there: '
                    'Move can bring it to your Projects folder.')
    lowered = [p.casefold() for p in (_windows_parts(path) if system == 'Windows' else path.parts)]
    if any(any(name == part or part.startswith(name + ' ') or part.startswith(name + '-') for name in SYNC_NAMES)
           for part in lowered) or '/library/cloudstorage/' in text.casefold().replace('\\', '/') \
            or '/library/mobile documents/' in text.casefold().replace('\\', '/'):
        return ('It is in a folder a sync service keeps. A sync service can copy a memory while it is being written, or '
                'move it off the disk to save space: Move can bring it to your Projects folder.')
    if not _inside(path, home):
        if system == 'Windows':
            return ('It is outside your user folder. On Windows a folder there can be read or changed by every user of '
                    'this PC, so Project Memory refuses to keep a memory in it: Move can bring it to your Projects folder.')
        return 'It is outside your home folder: Move can bring it to your Projects folder.'
    if system == 'Darwin':
        synced = icloud_desktop if icloud_desktop is not None else icloud_keeps_desktop(home)
        for name in ('Desktop', 'Documents'):
            if synced and _inside(path, home / name):
                return (f'It is in {name}, which iCloud keeps. iCloud can copy a memory while it is being written, or '
                        'move it off the disk to save space: Move can bring it to your Projects folder.')
    return None


def icloud_keeps_desktop(home):
    """macOS "Desktop & Documents Folders" in iCloud: its folders inside iCloud Drive are there (names only)."""
    drive = Path(home) / 'Library' / 'Mobile Documents' / 'com~apple~CloudDocs'
    try:
        return (drive / 'Desktop').is_dir() or (drive / 'Documents').is_dir()
    except OSError:
        return False


def risky(rows, home, system):
    """[(row, reason)] for project rows in risky places (rows: anything with .path)."""
    synced = icloud_keeps_desktop(home) if system == 'Darwin' else False
    out = []
    for row in rows:
        reason = risk(row.path, home, system, icloud_desktop=synced)
        if reason:
            out.append((row, reason))
    return out
