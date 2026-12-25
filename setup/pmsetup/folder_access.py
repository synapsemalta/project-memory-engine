# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.8 (F53): ask macOS for folder access on the first screen, and say what Setup waits for.

macOS asks before an app may use the Desktop, Documents or Downloads folder, and the app's
file access simply waits until the person answers. The prompt can sit behind other windows:
once Setup stayed on "Preparing" for three hours with no hint. Setup now opens one
project folder in each such folder once, on the first screen (before any long work), one at
a time; while macOS waits for an answer Setup says so in plain words, and Install / update
does the same before it opens the selected projects. The probe is passed in, so this is
tested without macOS. Nothing is read from the folder: one directory entry is looked at.
"""
from __future__ import annotations

import os
from pathlib import Path
import threading

# The user folders macOS protects with its own "may this app use your ... folder" prompt.
PROTECTED = ('Desktop', 'Documents', 'Downloads')
PATIENCE_S = 1.0   # an allowed folder answers at once; after this Setup says what it waits for
POLL_S = 0.25


def protected_folder(path, home):
    """'Desktop', 'Documents' or 'Downloads' when `path` lies inside that folder of `home`, else None."""
    try:
        relative = Path(os.path.abspath(path)).relative_to(Path(os.path.abspath(home)))
    except (ValueError, TypeError, OSError):
        return None
    return relative.parts[0] if relative.parts and relative.parts[0] in PROTECTED else None


def needed(paths, home):
    """{folder name: the first project path inside it}, in the order the projects come."""
    found = {}
    for path in paths:
        folder = protected_folder(path, home)
        if folder and folder not in found:
            found[folder] = str(path)
    return found


def open_folder(path):
    """The real probe: look at one entry of the project folder (macOS shows its prompt here and waits)."""
    with os.scandir(path) as entries:
        next(entries, None)


def waiting_message(folder):
    return (f'macOS is asking whether Project Memory Setup may use your {folder} folder; answer the prompt to '
            'continue. If you cannot see it, it may be behind this window.')


def denied_message(folder):
    return f'macOS does not let Project Memory Setup use your {folder} folder, so the projects there cannot be checked.'


def denied_remedy(folder, then='Then choose Retry. Nothing was changed.'):
    return (f'Open System Settings, then Privacy & Security, then Files and Folders, and turn on {folder} Folder for '
            f'Project Memory Setup. {then}')


def denied_line(folder):
    """The first screen's version: the project list says it, and Refresh list asks again."""
    return denied_message(folder) + ' ' + denied_remedy(folder, 'Then click Refresh list.')


def answer(probe, path, folder, *, emit, cancel=None, patience=PATIENCE_S, poll=POLL_S):
    """'allowed', 'denied' or 'unavailable' (moved, offline: the project list reports that itself).
    The probe runs in its own thread, so Setup can say what it waits for while macOS asks."""
    outcome = []
    done = threading.Event()

    def run():
        try:
            probe(path)
            outcome.append('allowed')
        except PermissionError:
            outcome.append('denied')
        except Exception:  # noqa: BLE001 - a missing or odd folder is not an access question
            outcome.append('unavailable')
        finally:
            done.set()

    threading.Thread(target=run, name='pm-folder-access', daemon=True).start()
    if done.wait(patience):
        return outcome[0]
    emit('access', waiting_message(folder), None)
    while not done.wait(poll):
        if cancel is not None and cancel.is_set():
            from .system import Cancelled
            raise Cancelled()
    return outcome[0]


def ask(paths, home, *, emit=None, cancel=None, probe=None, after=None, skip=(), patience=PATIENCE_S, poll=POLL_S):
    """Ask once for each protected folder that holds one of `paths`: {folder: answer}.
    `after` is said once an answer came after a wait (the line that was there before)."""
    emit = emit or (lambda *args: None)
    probe = probe or open_folder
    answers = {}
    for folder, path in needed(paths, home).items():
        if folder in skip:
            continue
        waited = []
        result = answer(probe, path, folder, emit=lambda *args: (waited.append(True), emit(*args)),
                        cancel=cancel, patience=patience, poll=poll)
        answers[folder] = result
        if waited and after:
            emit('access', after, None)
    return answers
