# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.2: Project Memory's Claude Code hook acts only for Claude Code.

Other apps read Claude Code's hook settings and run its hooks with their own events: Cursor ("third
party hooks"), GitHub Copilot (.claude/settings.json in a repository), Grok Build and Devin. Setup
registers its Claude Code hooks in ~/.claude/settings.json, so for anyone who also has one of those
apps the dispatcher could be called by them as if they were Claude Code, and save under "Claude Code
may save without asking". A call is taken as Claude Code's only when it has Claude Code's own shape:

- none of the fields only other apps send (Cursor: cursor_version, conversation_id, generation_id,
  workspace_roots; Grok Build and Copilot's camelCase form: hookEventName, sessionId, workspaceRoot);
- an event name in Claude Code's form (SessionStart, UserPromptSubmit, Stop, ...) and a session_id;
- a transcript_path in Claude Code's own folder: <.claude>/projects/... .jsonl, or under
  CLAUDE_CONFIG_DIR/projects when that is set. Every Claude Code hook event carries it; another app
  passes its own transcript or none.

Environment variables are not used: a hook inherits the environment it was started from (Claude Code
started in another app's terminal carries that app's variables), and Cursor sets CLAUDE_PROJECT_DIR
for compatibility. Anything else is ignored quietly (no output, no message); the dispatcher records a
content-free "not Claude Code" outcome. The engine's own hook (continuity_hook.py) applies the same rule.
"""
from __future__ import annotations

import os
import re

OTHER_APP_FIELDS = frozenset({'cursor_version', 'conversation_id', 'generation_id', 'workspace_roots',
                              'hookEventName', 'sessionId', 'workspaceRoot'})
EVENT = re.compile(r'^[A-Z][A-Za-z]{2,48}$')


def _segments(path):
    return [part.casefold() for part in re.split(r'[\\/]+', path) if part]


def _inside(path, folder):
    try:
        path = os.path.normcase(os.path.abspath(path))
        folder = os.path.normcase(os.path.abspath(folder))
    except (TypeError, ValueError):
        return False
    return path.startswith(folder.rstrip('\\/') + os.sep)


def claude_transcript(path, environ=None):
    """True for a transcript in Claude Code's own folder."""
    environ = os.environ if environ is None else environ
    if not isinstance(path, str) or not path.lower().endswith('.jsonl') or len(path) > 4096:
        return False
    if not (path.startswith('/') or re.match(r'^[A-Za-z]:[\\/]', path) or path.startswith('\\\\')):
        return False
    configured = environ.get('CLAUDE_CONFIG_DIR')
    if configured and _inside(path, os.path.join(configured, 'projects')):
        return True
    parts = _segments(path)
    return any(a == '.claude' and b == 'projects' for a, b in zip(parts, parts[1:]))


def claude_code_issue(event, environ=None):
    """None when this hook call has Claude Code's own shape, else a short content-free reason."""
    if not isinstance(event, dict):
        return 'not_an_event'
    if OTHER_APP_FIELDS & set(event):
        return 'other_app_event'
    name = event.get('hook_event_name')
    if not isinstance(name, str) or not EVENT.match(name):
        return 'not_a_claude_code_event'
    session = event.get('session_id')
    if not isinstance(session, str) or not session.strip():
        return 'no_session'
    if not claude_transcript(event.get('transcript_path'), environ):
        return 'not_a_claude_code_transcript'
    return None
