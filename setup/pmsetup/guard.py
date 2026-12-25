# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Every Setup button reports its own failure instead of failing silently.

A Qt signal handler that raises only writes to stderr, which a windowed app
hides, so the button looks dead. Buttons are connected through guarded(), which
shows the error instead. Qt-free so it can be tested without a display.
"""
from __future__ import annotations
import inspect
from .system import SetupError, Cancelled


def accepts_checked(callback):
    try:
        parameters = inspect.signature(callback).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL) for p in parameters)


def message(error):
    if isinstance(error, SetupError):
        remedy = f'\n\n{error.remedy}' if error.remedy else ''
        return f'{error}{remedy}\n\nDetails: {error.code}'
    return ('That did not work, so nothing more was done. Your selections are kept. Try again, and if it happens again '
            f'choose Help, then Diagnostics.\n\nDetails: {type(error).__name__}: {error}')


def guarded(callback, alert):
    takes_checked = accepts_checked(callback)

    def run(checked=False):
        try:
            return callback(checked) if takes_checked else callback()
        except Cancelled:
            return None
        except Exception as error:
            alert('Setup needs attention', message(error))
            return None
    return run
