# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""7.5.0: check every project at once, not one new chat per project.

An app's hooks are set up once for the whole app (Setup's dispatcher, at user level), so one real chat in any
project proves that the app runs them. What differs per project Setup checks by itself, with no chat:
- the project is registered for the app in Setup's state;
- its engine files are the ones Setup verified, or exactly this release's (the dispatcher's own check);
- its engine answers the check message as a real hook would: outcome "prompt_check", answered and never saved as a
  request (continuity_hook.py). Setup runs the project's hook program directly, never through an app's dispatcher,
  so a check can never be taken for the app running hooks.
A project whose own check passed is ticked as soon as one real chat in any project of that app has run the new
version (the same hook records as before). "Run the check for me" (optional, off unless chosen) starts that one chat
per app itself, through the app's own command line, in the background; it never uses a bypass or skip-permission
option, and success is read from the hook records, never from what the model replied.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import hook_outcomes
from .finish_steps import CHECK_PROMPT, HOOK_APPS, SHORT
from .project_links import project_name

CHECK_SECONDS = 15
APP_CHECK_SECONDS = 60
READY, PROBLEM = 'ready', 'problem'
REASONS = {
    'not_registered': 'Not set up for this app in Setup.',
    'helpers_changed': "Its Project Memory files changed since Setup checked them: choose Check setup for it.",
    'no_engine': 'Project Memory is not installed in this folder.',
    'engine_silent': 'Its Project Memory did not answer the check.',
    'moved_out': 'Its memory was moved to another computer (read-only here).',
    'copied': 'Its memory was copied here without Move in.',
    'other_computer': 'Its memory came from another computer without Move in.',
    'timeout': 'Its Project Memory took too long to answer.',
}


def _engine_answers(release, root, *, run=None, timeout=CHECK_SECONDS):
    """The project's own hook program, given the check message as the 'portable' host. Returns the engine's
    closed outcome code (prompt_check when it answered) or a reason code."""
    script = Path(root) / 'project_memory' / 'scripts' / 'continuity_hook.py'
    if not script.is_file():
        return 'no_engine'
    python = Path(release) / 'python' / ('python.exe' if os.name == 'nt' else 'bin/python3')
    interpreter = str(python) if python.is_file() else os.environ.get('PROJECT_MEMORY_CHECK_PYTHON') or 'python3'
    event = {'hook_event_name': 'UserPromptSubmit', 'cwd': str(root), 'session_id': 'project-memory-setup-check',
             'prompt': CHECK_PROMPT}
    with tempfile.TemporaryDirectory(prefix='pm-check-') as folder:
        outcome = Path(folder) / 'outcome.json'
        env = dict(os.environ, MEMORY_DIRECT_IO='1', PROJECT_MEMORY_HOOK_OUTCOME_FILE=str(outcome),
                   PROJECT_MEMORY_BACKGROUND='0', PROJECT_MEMORY_WATCH='0')
        runner = run or subprocess.run
        try:
            runner([interpreter, '-B', str(script), '--host', 'portable'], input=json.dumps(event).encode(), cwd=str(root),
                   env=env, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 'timeout'
        except OSError:
            return 'engine_silent'
        try:
            raw = json.loads(outcome.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return 'engine_silent'
    code = raw.get('code') if isinstance(raw, dict) else None
    return code if code in ('prompt_check', 'moved_out', 'copied', 'other_computer') else 'engine_silent'


def check_project(release, root, entry, *, run=None, verify=None):
    """One project: {'project', 'state': ready|problem, 'reason'}. Nothing is written in the project."""
    if not isinstance(entry, dict) or not [h for h in entry.get('hosts') or [] if h in HOOK_APPS + ('cowork',)]:
        return {'project': root, 'state': PROBLEM, 'reason': 'not_registered'}
    scripts = Path(root) / 'project_memory' / 'scripts'
    if not (scripts / 'continuity_hook.py').is_file():
        return {'project': root, 'state': PROBLEM, 'reason': 'no_engine'}
    if verify is None:
        from .engine_trust import verify_helpers as verify
    if verify(scripts, entry.get('engine_scripts', {}), release) is None:
        return {'project': root, 'state': PROBLEM, 'reason': 'helpers_changed'}
    code = _engine_answers(release, root, run=run)
    if code != 'prompt_check':
        return {'project': root, 'state': PROBLEM, 'reason': code}
    return {'project': root, 'state': READY, 'reason': None}


def check_all(release, state, *, run=None, verify=None, emit=None, cancel=None):
    """Every registered project, one after another (a few seconds each). emit(text) reports progress."""
    projects = (state or {}).get('projects') if isinstance(state, dict) else None
    out = []
    for root, entry in sorted((projects or {}).items(), key=lambda item: str(item[0]).lower()):
        if cancel is not None and cancel.is_set():
            break
        name = project_name(state, root)
        if emit:
            emit('Checking ' + str(name))
        row = check_project(release, root, entry, run=run, verify=verify)
        row.update(name=name, hosts=[h for h in (entry or {}).get('hosts') or [] if h in HOOK_APPS])
        out.append(row)
    return out


def app_heard(data, host, state, since):
    """Has any project of this app run its hooks with the new version since `since` (a real chat)?"""
    for root, entry in ((state or {}).get('projects') or {}).items():
        if isinstance(entry, dict) and host in (entry.get('hosts') or []):
            seen, _ = hook_outcomes.new_version_run(data, host, hook_outcomes.project_key(root), since)
            if seen == 'seen':
                return True
    return False


def lines(data, state, checks, *, since):
    """One line per checked project and app: 'seen' (a real chat ran it), 'ticked' (its check passed and another
    chat of the app ran the new version), 'ready' (its check passed: one chat in this app ticks it) or 'problem'."""
    heard = {host: app_heard(data, host, state, since) for host in HOOK_APPS}
    out = []
    for row in checks:
        for host in row.get('hosts') or []:
            seen, _ = hook_outcomes.new_version_run(data, host, hook_outcomes.project_key(row['project']), since)
            if seen == 'seen':
                status = 'seen'
            elif row['state'] != READY:
                status = PROBLEM
            else:
                status = 'ticked' if heard[host] else READY
            out.append({'project': row['project'], 'name': row['name'], 'host': host, 'app': SHORT[host],
                        'state': status, 'reason': REASONS.get(row.get('reason')) if status == PROBLEM else None})
    return out


def summary_text(rows):
    """The What's left step's text for those lines."""
    marks = {'seen': '✓', 'ticked': '✓', READY: '○', PROBLEM: '!'}
    text = []
    for row in rows:
        where = f'{row["name"]} in {row["app"]}'
        if row['state'] == 'seen':
            text.append(f'{marks["seen"]}  {where}')
        elif row['state'] == 'ticked':
            text.append(f'{marks["ticked"]}  {where} (checked; another {row["app"]} chat ran the new version)')
        elif row['state'] == READY:
            text.append(f'{marks[READY]}  {where}: checked, ready. One {row["app"]} chat in any project ticks it.')
        else:
            text.append(f'{marks[PROBLEM]}  {where}: {row["reason"] or "needs a look"}')
    return '\n'.join(text)


# ---------------------------------------------------------------- Run the check for me (one chat per app)
def find_codex_app_cli(loc, app=None, *, which=shutil.which):
    """7.6.0: Codex's program as Setup's own locator finds it, inside the ChatGPT or Codex app first (Mac:
    the app bundle's codex-cli; Windows: the app's and the Store package's resources), then PATH and the usual
    folders. Never the private copy Setup keeps for its hook review (source 'setup')."""
    if loc is None:
        return None
    from .codex_cli import cli_candidates
    try:
        for path, source in cli_candidates(loc, app, which=which):
            if source == 'setup':
                continue
            if loc.system == 'Windows' or os.access(path, os.X_OK):
                return str(path)
    except OSError:
        return None
    return None


def find_cli(host, *, which=shutil.which, home=None, loc=None, app=None):
    """The app's own command line program, or None. Never a copy Setup downloads. With Setup's locations (and the
    detected app) Codex is looked for inside the ChatGPT or Codex app too (7.6.0)."""
    if host == 'codex' and loc is not None:
        found = find_codex_app_cli(loc, app, which=which)
        if found:
            return found
    home = Path(home or Path.home())
    if host == 'claude-code':
        found = which('claude')
        candidates = [found] if found else []
        candidates += [str(home / '.claude/local/claude'), str(home / '.local/bin/claude'), '/opt/homebrew/bin/claude',
                       '/usr/local/bin/claude']
    elif host == 'codex':
        found = which('codex')
        candidates = [found] if found else []
        candidates += ['/opt/homebrew/bin/codex', '/usr/local/bin/codex', str(home / '.local/bin/codex')]
    else:
        return None
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def app_command(host, cli):
    """The one check turn, in the app's default (asking) permission mode. Never a bypass or skip option:
    Claude Code runs one turn with the small model and no tools; Codex runs read-only, low effort, not saved."""
    if host == 'claude-code':
        return [cli, '-p', CHECK_PROMPT, '--max-turns', '1', '--model', 'haiku', '--disallowedTools', 'mcp__*']
    if host == 'codex':
        return [cli, 'exec', '-s', 'read-only', '-c', 'model_reasoning_effort="low"', '--ephemeral', '--skip-git-repo-check',
                CHECK_PROMPT]
    raise ValueError('No command line check for ' + str(host))


def codex_hooks_allowed(state):
    trust = (((state or {}).get('integrations') or {}).get('codex') or {}).get('hook_trust')
    return isinstance(trust, dict) and trust.get('status') == 'trusted'


def run_app_check(data, state, host, root, *, run=None, cli=None, now=None, timeout=APP_CHECK_SECONDS, loc=None, app=None):
    """One check chat for `host` in project `root`. {'ok', 'reason'}: ok only when the hook records show this
    project's hook answered the check after the start (a real run of the app's hooks)."""
    if host == 'codex' and not codex_hooks_allowed(state):
        return {'ok': False, 'reason': 'Codex needs you to allow the Project Memory hooks first: choose Allow Project Memory in '
                                       'Setup (or type /hooks in Codex).'}
    cli = cli or find_cli(host, loc=loc, app=app)
    if not cli:
        return {'ok': False, 'reason': SHORT[host] + "'s command line program was not found on this computer."}
    started = time.time() if now is None else now
    runner = run or subprocess.run
    try:
        runner(app_command(host, cli), cwd=str(root), stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
               env=dict(os.environ))
    except subprocess.TimeoutExpired:
        pass
    except OSError as error:
        return {'ok': False, 'reason': SHORT[host] + ' could not be started (' + type(error).__name__ + ').'}
    key = hook_outcomes.project_key(root)
    entries = hook_outcomes.read(hook_outcomes.ring_path(data, host, key, 'UserPromptSubmit'))
    answered = [e for e in entries if e['started_at'] >= started - 1 and e.get('engine_code') == 'prompt_check'
                and e.get('status') == 'ok']
    if answered:
        return {'ok': True, 'reason': None}
    return {'ok': False, 'reason': SHORT[host] + ' ran the check, but its Project Memory hook did not answer. '
                                                 'Open a chat there yourself and paste the check prompt.'}
