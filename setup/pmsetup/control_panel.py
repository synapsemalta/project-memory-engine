# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.0: Setup's Control panel button.

It starts the installed release's control panel (app/panel.py) with Setup's private Python, or,
when one is already running for this account, the panel itself hands out a new one-time link.
Either way the panel prints one JSON line with the link, and Setup opens it in the browser. The
panel keeps running after Setup closes and stops by itself when it isn't used for 20 minutes.
Nothing here reads or changes a project; the panel does that, for the person, in the browser.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import urllib.parse

from . import VERSION
from .system import SetupError

START_SECONDS = 45


def command(loc):
    """The private Python and the panel of the installed release, or SetupError when not installed."""
    panel = loc.release / 'app' / 'panel.py'
    if not panel.is_file() or not loc.interpreter.is_file():
        raise SetupError('PANEL_NOT_INSTALLED', 'The control panel comes with Project Memory ' + VERSION + ', which isn’t installed yet.',
                         'Run Install / update first; then click Control panel.')
    return [str(loc.interpreter), '-I', '-B', str(panel), '--data', str(loc.data)]


def _first_line(stream, seconds):
    box = []
    reader = threading.Thread(target=lambda: box.append(stream.readline()), daemon=True)
    reader.start()
    reader.join(seconds)
    return box[0] if box else None


def start(loc, *, popen=subprocess.Popen, seconds=START_SECONDS):
    """The one-time link to open: from a new panel, or from the one already running."""
    args = command(loc)
    options = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.PIPE, 'stderr': subprocess.DEVNULL,
               'env': dict(os.environ, PYTHONDONTWRITEBYTECODE='1'), 'close_fds': True}
    if os.name == 'nt':
        options['creationflags'] = (getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    else:
        options['start_new_session'] = True   # it outlives Setup: closing Setup doesn't close the panel
    try:
        process = popen(args, **options)
    except OSError as error:
        raise SetupError('PANEL_START_FAILED', 'The control panel could not start: ' + str(error)[:200] + '.',
                         'Try again; if it happens again, open Diagnostics and keep the report.') from error
    threading.Thread(target=process.wait, daemon=True).start()   # no zombie left when it stops while Setup is open
    raw = _first_line(process.stdout, seconds)
    try:
        process.stdout.close()
    except (OSError, ValueError):
        pass
    if raw is None:
        try:
            process.kill()
        except OSError:
            pass
        raise SetupError('PANEL_START_TIMEOUT', 'The control panel did not answer in time.',
                         'Try again; if it happens again, open Diagnostics and keep the report.')
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise SetupError('PANEL_RESPONSE', 'The control panel sent an answer Setup cannot read.',
                         'Try again; if it happens again, open Diagnostics and keep the report.')
    if answer.get('ok') is not True:
        raise SetupError(str(answer.get('code') or 'PANEL_FAILED'), str(answer.get('message') or 'The control panel did not start.'),
                         str(answer.get('remedy') or 'Try again; if it happens again, open Diagnostics and keep the report.'))
    url = answer.get('url')
    if not link_ok(url, answer.get('port')):
        raise SetupError('PANEL_RESPONSE', 'The control panel sent a link Setup won’t open.',
                         'Try again; if it happens again, open Diagnostics and keep the report.')
    return url


def link_ok(url, port):
    """True for exactly http://127.0.0.1:<port>/open?t=<one-time code>, nothing else: no other
    host (even one dressed up as 127.0.0.1:<port>@...), no other page."""
    if not isinstance(url, str) or type(port) is not int or not 0 < port < 65536 or len(url) > 200:
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        named_port = parts.port
    except ValueError:
        return False
    return (parts.scheme == 'http' and parts.netloc == '127.0.0.1:' + str(port) and named_port == port
            and parts.path == '/open' and not parts.fragment
            and re.fullmatch(r't=[A-Za-z0-9_-]{20,100}', parts.query or '') is not None)
