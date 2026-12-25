# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""The OpenClaw hook acts only for calls from Project Memory's own OpenClaw plugin.

Setup registers the dispatcher for OpenClaw as `hook.py --host openclaw` inside its plugin; the host comes from
that command line, never from the event. A call is taken as the plugin's only when it has the plugin's shape:

- the plugin's marker: an "openclaw" object with format 1 and source "project-memory-openclaw";
- an event name the plugin sends (SessionStart, UserPromptSubmit, PostToolUse, Stop, PreCompact, PostCompact);
- a session_id that is an OpenClaw session UUID, optionally followed by "." and its lifecycle revision (a UUID);
- an absolute cwd (the agent's workspace folder);
- none of the fields other apps send (Claude Code's transcript_path, Cursor's and Copilot's own fields) and no
  prompt text (the plugin never sends any).

Anything else is ignored quietly; the dispatcher records a content-free "not OpenClaw" outcome. The engine's own
hook (continuity_hook.py) applies the same rule. Standard library only: hook.py's private Python loads it.
"""
from __future__ import annotations

import re

SOURCE = 'project-memory-openclaw'
EVENTS = frozenset({'SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'PostCompact'})
SESSION = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
                     r'(?:\.[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?\Z', re.I)
OTHER_APP_FIELDS = frozenset({'transcript_path', 'prompt', 'prompt_id', 'cursor_version', 'conversation_id',
                              'generation_id', 'workspace_roots', 'hookEventName', 'sessionId', 'workspaceRoot',
                              'thread_id', 'turn_id'})


def _absolute(path):
    return (isinstance(path, str) and 0 < len(path) <= 4096 and '\0' not in path and
            (path.startswith('/') or re.match(r'^[A-Za-z]:[\\/]', path) is not None or path.startswith('\\\\')))


def openclaw_issue(event):
    """None when this hook call has the plugin's own shape, else a short content-free reason."""
    if not isinstance(event, dict):
        return 'not_an_event'
    if OTHER_APP_FIELDS & set(event):
        return 'other_app_event'
    marker = event.get('openclaw')
    if not isinstance(marker, dict) or marker.get('format') != 1 or marker.get('source') != SOURCE:
        return 'not_the_openclaw_plugin'
    if event.get('hook_event_name') not in EVENTS:
        return 'not_an_openclaw_event'
    session = event.get('session_id')
    if not isinstance(session, str) or not SESSION.match(session):
        return 'no_session'
    if not _absolute(event.get('cwd')):
        return 'no_workspace'
    return None
