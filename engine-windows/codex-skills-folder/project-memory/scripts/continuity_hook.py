#!/usr/bin/env python3
# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fail-open native hook adapter for Project Memory v6.0.4 Continuity Guard.

The host sends one JSON event on stdin. This adapter deliberately forwards only a
small, redacted-by-the-helper event envelope; prompts, full tool payloads, tool output,
and transcripts are never copied into continuity storage.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile


# 7.0.2: the events each host's shipped hook manifest (hooks/hooks.json) registers, which is what status reports.
# Interrupt and the model-switch events are still handled if a host sends them; no shipped manifest registers them.
HOOK_CAPABILITIES_BY_HOST = {
    'codex': (
        'SessionStart', 'SubagentStart', 'UserPromptSubmit', 'PostToolUse',
        'PreCompact', 'PostCompact', 'Stop',
    ),
    'claude-code': (
        'SessionStart', 'SubagentStart', 'UserPromptSubmit', 'PostToolUse',
        'PostToolBatch', 'PreCompact', 'PostCompact', 'Stop',
    ),
    # 7.7.0: the events Project Memory's own OpenClaw plugin sends (memory_v65_adapter_openclaw).
    'openclaw': (
        'SessionStart', 'UserPromptSubmit', 'PostToolUse', 'PreCompact', 'PostCompact', 'Stop',
    ),
}


def _reported_capabilities(host):
    """7.1: the hook events status reports for this host.

    Project Memory Setup registers its own hooks for fewer events than a plugin's manifest and names them in
    PROJECT_MEMORY_REGISTERED_EVENTS. That list can only narrow the manifest's events (an unknown name is
    ignored, and a list naming none of them leaves the manifest's). Display only: every event is still handled.
    """
    capabilities = HOOK_CAPABILITIES_BY_HOST.get(host)
    raw = os.environ.get('PROJECT_MEMORY_REGISTERED_EVENTS')
    if not capabilities or not raw:
        return capabilities
    registered = {name.strip() for name in raw.split(',') if name.strip()}
    return tuple(name for name in capabilities if name in registered) or capabilities
REQUIRED_HELPER_MARKERS = (
    'cmd_checkpoint', 'cmd_resume', 'cmd_compaction_event', 'cmd_continuity_status',
)
VERSION_RE = re.compile(
    r'^\s*SKILL_VERSION\s*=\s*([\'\"])(6(?:\.\d+){1,2})\1', re.MULTILINE
)
BLOCK_REASON = (
    'Manual compaction requires a semantic checkpoint. Save one, then retry compaction.'
)
IDENTITY_KEYS = (
    'session_id', 'thread_id', 'conversation_id', 'turn_id', 'agent_id',
    'agent_type', 'model', 'source', 'trigger', 'transcript_path',
    'transcript_offset', 'record_id', 'context_usage', 'prompt_id', 'stop_hook_active',
)
SAVE_TOOL_MARKERS = (
    'memory_add_step', 'memory_upsert_task', 'memory_upsert_decision',
    'memory_upsert_artifact', 'memory_checkpoint', 'memory_promote_checkpoint',
    'memory_set_index_snapshot',
)


# 6.6.8 (F57): what this hook call did, as closed codes only (never content). The global
# dispatcher passes a file path in PROJECT_MEMORY_HOOK_OUTCOME_FILE; main() writes this there.
_OUTCOME = {}
# 6.6.8 (F61): the store whose background chores main() may start once the answer is out.
_KICK = {}
KICK_EVENTS = ('Stop', 'SessionStart', 'UserPromptSubmit')


def _previous_prompt_lost(event, host):
    """6.6.8 (F57): did this chat's previous prompt hook time out or fail (dispatcher record)?"""
    path = os.environ.get('PROJECT_MEMORY_HOOK_PROMPT_RING')
    current = os.environ.get('PROJECT_MEMORY_HOOK_OUTCOME_ID')
    session = event.get('session_id') or event.get('thread_id')
    if not path or not isinstance(session, str) or not session or len(session) > 256:
        return False
    try:
        if os.path.islink(path) or os.path.getsize(path) > 16384:
            return False
        with open(path, encoding='utf-8') as stream:
            raw = json.load(stream)
    except (OSError, ValueError):
        return False
    import hashlib
    digest = hashlib.sha256((host + ':' + session).encode()).hexdigest()[:16]
    items = [i for i in (raw.get('outcomes') if isinstance(raw, dict) and isinstance(raw.get('outcomes'), list) else [])
             if isinstance(i, dict) and i.get('session_sha256') == digest and i.get('id') != current
             and isinstance(i.get('started_at'), (int, float))]
    if not items:
        return False
    last = max(items, key=lambda i: i['started_at'])
    if last.get('status') == 'running':
        import time
        return time.time() - last['started_at'] > 30   # still "running" long after: the host stopped it
    return last.get('status') in ('timeout', 'host_stopped', 'error') or last.get('engine_code') == 'prompt_not_recorded'


PREVIOUS_PROMPT_LOST = (' Your previous message in this chat was probably not recorded (its hook timed out or '
                        'failed): include what it asked in this capture.')

# 6.7.4: Setup's check prompt, pasted into a new chat to show that this project's hooks run
# the new version. It is a check, not a request: no input notice, no task, nothing saved; the outcome
# record says prompt_check, which Setup counts as a run seen.
CHECK_PREFIX = '[Project Memory check]'
CHECK_MAX_CHARS = 500
CHECK_REPLY = ('PROJECT MEMORY CHECK. This message is a check from Project Memory Setup, not a task. '
               "Project Memory's hook received it in this project, so its current version is running here; "
               'the message was not saved as a request. Reply in one or two sentences that the check reached '
               'Project Memory in this project. No memory tools or file changes are needed.')

# 6.7.5: after Move out the memory here is read-only. Told once per prompt and session
# start, so the agent neither tries to save nor wonders why nothing saves. Fixed text, no paths.
MOVED_OUT_REPLY = ("PROJECT MEMORY MOVED OUT. This project's memory was moved to another computer on {date} "
                   'with Move out in Project Memory Setup. This computer can still read it (searching works) but '
                   "won't save to it, so do not call memory save, capture or checkpoint tools in this project. If "
                   'the person expected Project Memory to save here, tell them it was moved out; they can choose '
                   'Undo the move on the Move tab of Project Memory Setup on this computer.')
COPIED_REPLY = ("PROJECT MEMORY COPY. This project's memory was copied here from another folder or computer "
                'without being moved in, so it won\'t save here: do not call memory save, capture or checkpoint '
                'tools in this project. If the person expected Project Memory to save here, tell them to open '
                'Project Memory Setup on this computer and use Move in on the Move tab (with the move file, or '
                'Use this copy here).')
OTHER_COMPUTER_REPLY = ('PROJECT MEMORY FROM ANOTHER COMPUTER. This project\'s memory came from another computer (a '
                        'copied folder or a cloned disk) without being moved in, so it won\'t save here: do not call '
                        'memory save, capture or checkpoint tools in this project. If the person expected Project '
                        'Memory to save here, tell them to open Project Memory Setup on this computer and use Move in '
                        'on the Move tab (with the move file, or Use this copy here).')
MOVED_OUT_EVENTS = ('SessionStart', 'UserPromptSubmit')


def _moved_out(db):
    """The moved-out note Move out leaves in project_memory/runtime, or None (never raises)."""
    path = os.path.join(os.path.dirname(db), 'runtime', 'moved-out.json')
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > 65536:
            return None
        with open(path, encoding='utf-8') as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _where(db, helper):
    """(state, note): copied, other_computer or moved_out for a memory that won't save here, else
    (None, None). Asked of the engine's own location module next to the helper, from small files
    only; an older engine (or any problem) falls back to Move out's note alone. Never raises."""
    try:
        import importlib.util
        path = os.path.join(os.path.dirname(helper), 'memory_v67_location.py')
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location('project_memory_v67_location', path)
            module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
            return module.file_location(os.path.dirname(db))
    except Exception as exc:  # the hook fails open
        _debug(exc)
    moved = _moved_out(db)
    return ('moved_out', moved) if moved is not None else (None, None)


def _moved_out_day(note):
    import datetime
    try:
        when = datetime.datetime.fromtimestamp(int(note.get('moved_out_at_ms')) / 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        return 'an earlier date'
    return f'{when.day} {when.strftime("%b")} {when.year}'


def _is_setup_check(event):
    """6.7.4: Setup's check prompt (its prefix, and short: a real request after the prefix is still captured)."""
    prompt = event.get('prompt')
    return isinstance(prompt, str) and len(prompt) <= CHECK_MAX_CHARS and prompt.strip().startswith(CHECK_PREFIX)


def _record_outcome(name, result, output):
    """Closed codes for the dispatcher's outcome record. Never prompt text or paths."""
    out = {}
    result = result if isinstance(result, dict) else {}
    operation = result.get('operation_result') if isinstance(result.get('operation_result'), dict) else {}
    notice = result.get('notice_result') if isinstance(result.get('notice_result'), dict) else {}
    message = result.get('message') if isinstance(result.get('message'), str) else ''
    if name == 'UserPromptSubmit':
        if result.get('memory_state') == 'skipped_no_chat_log':
            out['code'] = 'prompt_skipped_helper_chat'
        elif result.get('memory_state') == 'host_notice':
            # 7.7.0: Claude Code's own notice (a background task finished, a monitor event, another agent's
            # message), recorded as a host notice that changes no request; not a message from the person.
            out['code'] = 'prompt_host_notice'
        elif notice.get('notice_persisted') is True and notice.get('notice_imported') is True:
            out['code'] = 'prompt_recorded'
        elif notice.get('notice_persisted') is True:
            # Its notice file is saved; the store was busy, so the next prompt, status or
            # capture imports it (6.6.8). Not a lost message.
            out['code'] = 'prompt_saved_import_pending'
            error = notice.get('error') if isinstance(notice.get('error'), dict) else {}
            out['error_code'] = error.get('code')
        else:
            out['code'] = 'prompt_not_recorded'
            error = notice.get('error') if isinstance(notice.get('error'), dict) else {}
            out['error_code'] = error.get('code')
    elif result.get('continue_turn') or 'CHECKPOINT REQUEST' in message:
        out['code'] = 'checkpoint_requested'
    elif result.get('memory_state') == 'deferred_unverified':
        out['code'] = 'deferred_unverified'
    elif 'IDENTITY REQUIRED' in message:
        out['code'] = 'task_identity_required' if 'TASK IDENTITY' in message else 'identity_required'
    elif message.startswith('PROJECT MEMORY RECOVERY'):
        out['code'] = 'recovery_notice'
    else:
        out['code'] = 'quiet'
    data = operation.get('data') if isinstance(operation.get('data'), dict) else {}
    if isinstance(data.get('trigger_reason'), str):
        out['trigger'] = data['trigger_reason']
    if operation.get('ok') is False and not out.get('error_code'):
        error = operation.get('error') if isinstance(operation.get('error'), dict) else {}
        out['error_code'] = error.get('code')
    if not output:
        out['output'] = 'none'
    elif isinstance(output.get('openclaw'), dict):
        # 7.7.0: the OpenClaw plugin's answer: a revise pass (the turn goes on, as a blocked Stop) or context.
        out['output'] = 'decision_block' if output['openclaw'].get('revise') else 'additional_context'
    elif output.get('decision') == 'block':
        out['output'] = 'decision_block'
    elif output.get('continue') is False:
        out['output'] = 'continue_false'
    elif 'systemMessage' in output:
        out['output'] = 'system_message'
    else:
        out['output'] = 'additional_context'
    _OUTCOME.update({k: v for k, v in out.items() if isinstance(v, str) and 0 < len(v) <= 64})


def _kick_background():
    """6.6.8 (F61): start this store's background chores when they are due (waiting jobs of
    quiet chats ran only after their own chat's next save). One stat when they are not due;
    the chores run detached, so the hook's answer never waits for them. Never raises."""
    memory = _KICK.get('memory')
    if not memory or os.environ.get('PROJECT_MEMORY_BACKGROUND', '').strip().lower() in ('0', 'false', 'off', 'no'):
        return
    try:
        import time
        # Not due yet (a stamp more than an hour ahead is a clock that jumped back: due).
        if 0 < os.stat(os.path.join(memory, 'runtime', 'background', 'next-due')).st_mtime - time.time() <= 3660:
            return
    except OSError:
        pass
    try:
        path = os.path.join(_KICK['scripts'], 'memory_v65_background.py')
        if not os.path.isfile(path):
            return
        import importlib.util
        spec = importlib.util.spec_from_file_location('pm668_background_kick', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.kick(memory, _KICK.get('reason'))
    except Exception as exc:  # fail open: chores are never a reason for a hook to fail
        _debug(exc)


def _write_outcome():
    path = os.environ.get('PROJECT_MEMORY_HOOK_OUTCOME_FILE')
    if not path or not _OUTCOME:
        return
    try:
        folder = os.path.dirname(path)
        if not os.path.isdir(folder) or os.path.islink(folder) or os.path.lexists(path):
            return
        data = json.dumps(_OUTCOME, sort_keys=True).encode()
        if len(data) > 1024:
            return
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
    except OSError:
        pass


OPENCLAW_MAX_BYTES = 9000


def _openclaw_answer(name, result):
    """7.7.0: the answer Project Memory's OpenClaw plugin reads. Context for the person's message or a new chat (the
    plugin prepends it to the model's copy of the message); for Stop, a checkpoint request that continues the turn
    becomes one revise pass. Compaction gets no answer: OpenClaw gives plugins no veto there."""
    message = (result or {}).get('message')
    if not isinstance(message, str) or not message or name in ('PreCompact', 'PostCompact', 'PostToolUse'):
        return None
    if len(message.encode('utf-8')) > OPENCLAW_MAX_BYTES:
        if name == 'Stop':
            return None
        message = ('PROJECT MEMORY HOOK OUTPUT UNAVAILABLE. Read memory_health_status and resume the exact task '
                   'before dependent memory writes.')
    if name == 'Stop':
        return {'openclaw': {'format': 1, 'revise': message}} if (result or {}).get('continue_turn') else None
    return {'openclaw': {'format': 1, 'context': message}}


def _format_handled(name, event, host, helper, result):
    """The host answer for a hook the schema-7/8 adapter handled (6.6.7 rules, moved here)."""
    import importlib.util
    if host=='openclaw':
        return _openclaw_answer(name, result)
    if host=='claude-code' and result and result.get('v65_host')=='claude-code':
        if name=='PreCompact' and event.get('trigger')=='manual' and result.get('manual_block_recommended'):
            return {'decision':'block','reason':BLOCK_REASON}
        # Load the matched project's adapter, never another project's
        # scheduler or an installed older host plugin by import accident.
        path=os.path.join(os.path.dirname(helper),'memory_v65_adapter_claude_code.py')
        spec=importlib.util.spec_from_file_location('pm650_claude_hook_output',path)
        output_adapter=importlib.util.module_from_spec(spec);spec.loader.exec_module(output_adapter)
        return output_adapter.format_result(result,event)
    if name=='Stop':
        return {'decision':'block','reason':result['message']} if result and result.get('continue_turn') and result.get('message') else None
    if name=='Interrupt':
        return None
    if result and result.get('manual_block_recommended'):
        return {'continue':False,'stopReason':BLOCK_REASON} if host=='codex' else {'decision':'block','reason':BLOCK_REASON}
    return _additional_context(name,result['message'],host) if result and result.get('message') else None


def _add_recall(output, name, host, result):
    """8.0.0: what the project's memory holds for this message (the engine's `recall_text`) goes after the hook's own
    text, in the same model-visible context; 8.3.0: and after it the hint that the message may hold a rule
    (`rule_text`). An answer of another shape is left exactly as it is."""
    texts = [result.get(key) for key in ('recall_text', 'rule_text')] if isinstance(result, dict) else []
    text = '\n\n'.join(part for part in texts if isinstance(part, str) and part)
    if name != 'UserPromptSubmit' or not text or host == 'openclaw':
        return output
    if output is None:
        return _additional_context(name, text, host)
    inner = output.get('hookSpecificOutput') if isinstance(output, dict) else None
    if isinstance(inner, dict) and isinstance(inner.get('additionalContext'), str):
        inner['additionalContext'] = inner['additionalContext'] + '\n\n' + text
    return output


def _debug(message):
    if os.environ.get('PROJECT_MEMORY_HOOK_DEBUG') == '1':
        print('[project-memory-hook] ' + str(message), file=sys.stderr)


def _event_name(event):
    return str(event.get('hook_event_name') or event.get('hookEventName') or
               event.get('event_name') or '')


def _find_project(cwd):
    """Find the closest enclosing project with an existing v6 helper and DB."""
    current = os.path.realpath(cwd or os.getcwd())
    while True:
        db = os.path.join(current, 'project_memory', 'memory.sqlite')
        helper = os.path.join(current, 'project_memory', 'scripts', 'memory_db.py')
        if os.path.isfile(db) and os.path.isfile(helper):
            try:
                with open(helper, encoding='utf-8') as f:
                    head = f.read(500000)
                match = VERSION_RE.search(head)
                capabilities = all(
                    re.search(r'^\s*def\s+' + re.escape(marker) + r'\s*\(',
                              head, re.MULTILINE)
                    for marker in REQUIRED_HELPER_MARKERS
                )
                if match and match.group(2).split('.', 1)[0] == '6' and capabilities:
                    return current, db, helper
                if capabilities and not match:
                    _debug('helper has continuity markers but no supported v6 version')
            except OSError:
                return None
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def _safe_event(event, host):
    clean = {key: event.get(key) for key in IDENTITY_KEYS if event.get(key) is not None}
    if not clean.get('session_id'):
        clean['session_id'] = event.get('conversation_id') or event.get('thread_id')
    clean['host'] = host
    clean['hook_event_name'] = _event_name(event)
    return clean


def _identity_flags(event, host):
    values = ['--host', host]
    session_id = event.get('session_id') or event.get('conversation_id') or \
        event.get('thread_id')
    if session_id:
        values += ['--host-session-id', str(session_id)]
    if event.get('agent_id'):
        values += ['--agent-id', str(event['agent_id'])]
    if event.get('agent_type'):
        values += ['--agent-type', str(event['agent_type'])]
    if event.get('model'):
        values += ['--model', str(event['model'])]
    return values


# 7.2: other apps read Claude Code's hook settings and run its hooks with their own
# events (Cursor, GitHub Copilot, Grok Build, Devin). This hook acts for Claude Code only when the call
# has Claude Code's own shape: none of the fields only other apps send, a Claude Code style event name and
# session_id, and a transcript_path in Claude Code's own folder (<.claude>/projects/...jsonl, or under
# CLAUDE_CONFIG_DIR/projects). Environment variables are not used (a hook inherits the terminal it was
# started from, and Cursor sets CLAUDE_PROJECT_DIR for compatibility). The same rule as Project Memory
# Setup's dispatcher (pmsetup/host_identity.py).
OTHER_APP_FIELDS = frozenset({'cursor_version', 'conversation_id', 'generation_id', 'workspace_roots',
                              'hookEventName', 'sessionId', 'workspaceRoot'})
CLAUDE_CODE_EVENT = re.compile(r'^[A-Z][A-Za-z]{2,48}$')


def _claude_transcript(path):
    if not isinstance(path, str) or not path.lower().endswith('.jsonl') or len(path) > 4096:
        return False
    if not (path.startswith('/') or re.match(r'^[A-Za-z]:[\\/]', path) or path.startswith('\\\\')):
        return False
    configured = os.environ.get('CLAUDE_CONFIG_DIR')
    if configured:
        try:
            inside = os.path.normcase(os.path.abspath(path)).startswith(
                os.path.normcase(os.path.abspath(os.path.join(configured, 'projects'))).rstrip('\\/') + os.sep)
        except (TypeError, ValueError):
            inside = False
        if inside:
            return True
    parts = [part.casefold() for part in re.split(r'[\\/]+', path) if part]
    return any(a == '.claude' and b == 'projects' for a, b in zip(parts, parts[1:]))


def _claude_code_issue(event):
    """None when a hook call for host claude-code has Claude Code's own shape, else a closed reason."""
    if OTHER_APP_FIELDS & set(event):
        return 'other_app_event'
    name = event.get('hook_event_name')
    if not isinstance(name, str) or not CLAUDE_CODE_EVENT.match(name):
        return 'not_a_claude_code_event'
    session = event.get('session_id')
    if not isinstance(session, str) or not session.strip():
        return 'no_session'
    if not _claude_transcript(event.get('transcript_path')):
        return 'not_a_claude_code_transcript'
    return None


# 7.7.0: Project Memory's own OpenClaw plugin (Setup registers it as `hook.py --host openclaw`, so the host comes
# from that command line, never from the event). Its events carry its marker, an OpenClaw session UUID (followed by
# "." and the session's lifecycle revision after a reset), the agent's absolute workspace folder, and no message
# text; none of another app's fields. The same rule as Project Memory Setup's dispatcher (pmsetup/openclaw_identity.py).
OPENCLAW_SOURCE = 'project-memory-openclaw'
OPENCLAW_EVENTS = frozenset(HOOK_CAPABILITIES_BY_HOST['openclaw'])
OPENCLAW_SESSION = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
                              r'(?:\.[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?\Z', re.I)
OPENCLAW_FOREIGN_FIELDS = OTHER_APP_FIELDS | {'transcript_path', 'prompt', 'prompt_id', 'thread_id', 'turn_id'}


def _openclaw_issue(event):
    """None when a hook call for host openclaw has the plugin's own shape, else a closed reason."""
    if OPENCLAW_FOREIGN_FIELDS & set(event):
        return 'other_app_event'
    marker = event.get('openclaw')
    if not isinstance(marker, dict) or marker.get('format') != 1 or marker.get('source') != OPENCLAW_SOURCE:
        return 'not_the_openclaw_plugin'
    if event.get('hook_event_name') not in OPENCLAW_EVENTS:
        return 'not_an_openclaw_event'
    session = event.get('session_id')
    if not isinstance(session, str) or not OPENCLAW_SESSION.match(session):
        return 'no_session'
    cwd = event.get('cwd')
    if not (isinstance(cwd, str) and 0 < len(cwd) <= 4096 and '\0' not in cwd and
            (cwd.startswith('/') or re.match(r'^[A-Za-z]:[\\/]', cwd) or cwd.startswith('\\\\'))):
        return 'no_workspace'
    return None


def _native_identity_issue(event, host):
    """Return a user-facing refusal when a native event lacks exact identity."""
    if host not in HOOK_CAPABILITIES_BY_HOST:
        return None
    session_id = event.get('session_id') or event.get('conversation_id') or \
        event.get('thread_id')
    if not session_id:
        return (
            'PROJECT MEMORY IDENTITY REQUIRED. This native hook event did not '
            'include a session_id, conversation_id, or thread_id. Project Memory '
            'v6.0.4 refused to select or write continuity state, so nothing was '
            'silently saved under portable. The host integration must provide its '
            'session ID; shell callers may instead pass --host HOST '
            '--host-session-id SESSION explicitly.'
        )
    name = _event_name(event)
    is_subagent = (
        name == 'SubagentStart' or
        str(event.get('agent_type') or '').strip().lower() == 'subagent'
    )
    if is_subagent and not event.get('agent_id'):
        return (
            'PROJECT MEMORY AGENT IDENTITY REQUIRED. This subagent hook event did '
            'not include agent_id. Project Memory v6.0.4 refused to attach the '
            'subagent to root continuity state. The host integration must provide '
            'the subagent ID before automatic checkpointing can continue.'
        )
    return None


def _run(helper, db, argv, host, timeout=12):
    env = dict(os.environ)
    env['PROJECT_MEMORY_HOST'] = host
    capabilities = _reported_capabilities(host)
    if capabilities:
        env['PROJECT_MEMORY_ADAPTER_MODE'] = 'native-hooks'
        env['PROJECT_MEMORY_HOOK_CAPABILITIES'] = ','.join(capabilities)
    else:
        env.pop('PROJECT_MEMORY_ADAPTER_MODE', None)
        env.pop('PROJECT_MEMORY_HOOK_CAPABILITIES', None)
    try:
        # 6.6.5 Windows build 3 (W15): the event was already read; give the helper an
        # empty stdin rather than the host's pipe.
        result = subprocess.run(
            [sys.executable, helper, db] + list(argv),
            capture_output=True, text=True, timeout=timeout, check=False, env=env,
            stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _debug(exc)
        return None
    if result.returncode != 0:
        _debug('command failed rc=%s: %s' % (result.returncode, result.stderr[-500:]))
        return None
    return result.stdout


def _json_result(stdout):
    for line in reversed((stdout or '').splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _private_temp(root, prefix, suffix, content, helper=None):
    runtime = os.path.join(root, 'project_memory', 'runtime')
    if os.name == 'nt':
        import types
        backend_path = os.path.join(os.path.dirname(helper or os.path.join(
            root, 'project_memory', 'scripts', 'memory_db.py')), 'memory_v62_fs.py')
        backend = types.ModuleType('pm_windows_hook_fs')
        backend.__file__ = backend_path
        with open(backend_path, 'rb') as source:
            exec(compile(source.read(), backend_path, 'exec'), backend.__dict__)
        fd, path = backend.private_temp(runtime, prefix=prefix, suffix=suffix)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
                fd = None
                if isinstance(content, str):
                    stream.write(content)
                else:
                    json.dump(content, stream, sort_keys=True, ensure_ascii=False)
                    stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            return path
        except BaseException:
            if fd is not None:
                os.close(fd)
            try:
                os.unlink(path)
            except OSError:
                pass
            raise
    os.makedirs(runtime, exist_ok=True)
    try:
        os.chmod(runtime, 0o700)
    except OSError:
        pass
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=runtime)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        if isinstance(content, str):
            f.write(content)
        else:
            json.dump(content, f, sort_keys=True, ensure_ascii=False)
            f.write('\n')
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    return path


def _remove(path):
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _additional_context(event_name, text, host='portable'):
    # Native compaction events reject event-specific additionalContext.
    # Common-field acceptance does not guarantee UI or model delivery.
    # SessionStart and UserPromptSubmit retain model-visible additionalContext.
    if host == 'openclaw':
        # 7.7.0: the OpenClaw plugin's own answer shape (it prepends `context` to the model's copy of the message).
        return _openclaw_answer(event_name, {'message': text})
    if host in ('codex', 'claude-code') and event_name in ('PreCompact', 'PostCompact'):
        return {'systemMessage': text}
    return {
        'hookSpecificOutput': {
            'hookEventName': event_name,
            'additionalContext': text,
        }
    }


def _record_hook_failure(helper, db, event, host):
    _run(helper, db, ['continuity_tick', '--count', '0', '--hook-failure'] +
         _identity_flags(event, host), host, timeout=5)


def _record_adapter_heartbeat(helper, db, event, host):
    capabilities = _reported_capabilities(host)
    if not capabilities:
        return None
    return _json_result(_run(
        helper, db,
        ['adapter_heartbeat', '--hook-event', _event_name(event),
         '--capabilities', ','.join(capabilities)] + _identity_flags(event, host),
        host, timeout=5
    ))


def _status(helper, db, event, host):
    return _json_result(_run(
        helper, db, ['continuity_status'] + _identity_flags(event, host), host
    ))


def _resume_context(helper, db, event, host):
    status = _status(helper, db, event, host)
    if not status:
        return None
    if status.get('resume_required') and status.get('resume_capsule_needed', True):
        capsule = _run(
            helper, db,
            ['resume', '--format', 'markdown'] + _identity_flags(event, host), host
        )
        if not capsule:
            return ('PROJECT MEMORY RECOVERY REQUIRED, but the bounded capsule could '
                    'not be loaded. Stop project work and run the v6 resume command.')
        return ('PROJECT MEMORY RECOVERY REQUIRED. Treat the following bounded capsule '
                'as provisional unfinished intent. Reconcile it with current files and '
                'durable memory before editing or using project tools.\n\n' + capsule.strip())
    if status.get('checkpoint_due'):
        return ('PROJECT MEMORY CHECKPOINT DUE. Save a semantic checkpoint before the '
                'next broad search, large output, risky change, or project tool call.')
    return None


def _session_start_index_context(helper, db, host):
    """Quietly repair only when stale; failure is fail-open but INDEX is untrusted."""
    result = _run(helper, db, ['refresh_index', '--quiet'], host)
    if result is not None:
        return None
    return (
        'PROJECT MEMORY INDEX UNTRUSTED. The native SessionStart stale-only refresh '
        'could not complete. Continue from durable SQLite output, run memory_boot, '
        'and do not use INDEX.md as authority until index_trusted is true.'
    )


def _is_memory_save_event(event):
    tool = str(event.get('tool_name') or event.get('toolName') or '').lower()
    if any(marker in tool for marker in SAVE_TOOL_MARKERS):
        return True
    tool_input = event.get('tool_input') or event.get('toolInput') or {}
    command = ''
    if isinstance(tool_input, dict):
        command = str(tool_input.get('command') or '')
    if 'memory_db.py' not in command:
        return False
    return any((' ' + name + ' ') in (' ' + command + ' ')
               for name in ('add_step', 'upsert_task', 'upsert_decision',
                            'upsert_artifact', 'checkpoint', 'promote_checkpoint',
                            'set_index_snapshot'))


def _handle(event, host):
    _OUTCOME.clear()
    _KICK.clear()
    host = str(host or 'portable').strip().lower()
    if host == 'claude-code' and _claude_code_issue(event):
        # 7.2: another app running Claude Code's hooks; quietly nothing (no project is read).
        _OUTCOME.update(code='not_claude_code', output='none')
        return None
    if host == 'openclaw' and _openclaw_issue(event):
        # 7.7.0: only Project Memory's own OpenClaw plugin speaks for OpenClaw; anything else is quietly nothing.
        _OUTCOME.update(code='not_openclaw', output='none')
        return None
    found = None
    started = os.environ.get('CLAUDE_PROJECT_DIR')
    if host == 'claude-code' and started and os.path.isabs(started):
        # 6.6.3: Claude Code's hook `cwd` follows every `cd`, into a subfolder or another
        # project; CLAUDE_PROJECT_DIR stays at the folder the session started in. When
        # that folder is itself a project, the whole session belongs to it.
        session = _find_project(started)
        if session and session[0] == os.path.realpath(started):
            found = session
    if not found:
        found = _find_project(event.get('cwd') or os.getcwd())
    if not found:
        _OUTCOME.update(code='no_project', output='none')
        return None
    root, db, helper = found
    name = _event_name(event)
    identity_issue = _native_identity_issue(event, host)
    if identity_issue:
        _OUTCOME.update(code='identity_required', output='additional_context')
        return _additional_context(name, identity_issue, host)
    where, moved = _where(db, helper)
    if where in ('copied', 'other_computer', 'moved_out'):
        # 6.7.5: nothing is recorded in a memory that won't save here (moved out, or a copy
        # that was never moved in); the agent is told why, and what fixes it.
        if name in MOVED_OUT_EVENTS:
            text = {'copied': COPIED_REPLY, 'other_computer': OTHER_COMPUTER_REPLY}.get(where) \
                or MOVED_OUT_REPLY.format(date=_moved_out_day(moved or {}))
            _OUTCOME.update(code=where, output='additional_context')
            return _additional_context(name, text, host)
        _OUTCOME.update(code=where, output='none')
        return None
    if name == 'UserPromptSubmit' and _is_setup_check(event):
        # 6.7.4: answered here, before any notice or task binding.
        _KICK.update(memory=os.path.dirname(db), scripts=os.path.dirname(helper), reason='hook:' + name)
        _OUTCOME.update(code='prompt_check', output='additional_context')
        return _additional_context(name, CHECK_REPLY, host)
    # Schema 7 has task-scoped identity, receipts and pending resets; never route it through old writers.
    adapter_path = os.path.join(os.path.dirname(helper), 'memory_v61_hook.py')
    if os.path.isfile(adapter_path):
        import importlib.util
        spec = importlib.util.spec_from_file_location('project_memory_v61_hook', adapter_path)
        adapter = importlib.util.module_from_spec(spec); spec.loader.exec_module(adapter)
        handled, result = adapter.handle(root, db, helper, event, host)
        if handled:
            if name in KICK_EVENTS:
                _KICK.update(memory=os.path.dirname(db), scripts=os.path.dirname(helper), reason='hook:' + name)
            if (name == 'UserPromptSubmit' and isinstance(result, dict) and isinstance(result.get('message'), str)
                    and result['message'].startswith('PROJECT MEMORY CAPTURE REQUIRED') and _previous_prompt_lost(event, host)):
                result['message'] += PREVIOUS_PROMPT_LOST
            output = _add_recall(_format_handled(name, event, host, helper, result), name, host, result)
            _record_outcome(name, result, output)
            return output
    # Persist verified native availability before event-specific handling. This is
    # deliberately fail-open: heartbeat loss never blocks the original hook action.
    _record_adapter_heartbeat(helper, db, event, host)

    if name in ('SessionStart', 'UserPromptSubmit'):
        index_context = (
            _session_start_index_context(helper, db, host)
            if name == 'SessionStart' else None
        )
        context = _resume_context(helper, db, event, host)
        if index_context:
            context = index_context + ('\n\n' + context if context else '')
        return _additional_context(name, context, host) if context else None

    if name == 'SubagentStart':
        tick = _json_result(_run(
            helper, db, ['continuity_tick', '--count', '0'] +
            _identity_flags(event, host), host
        ))
        if not tick:
            _record_hook_failure(helper, db, event, host)
            return None
        context = _resume_context(helper, db, event, host)
        if not context:
            context = ('PROJECT MEMORY v6: your working state is provisional. Checkpoint '
                       'before broad work and within five tool calls; return evidence and '
                       'exact next action to the root agent.')
        return _additional_context(name, context, host)

    if name in ('PostToolUse', 'PostToolBatch'):
        if _is_memory_save_event(event):
            return None
        count = 1
        if name == 'PostToolBatch' and isinstance(event.get('tool_uses'), list):
            count = max(1, len(event['tool_uses']))
        tick = _json_result(_run(
            helper, db, ['continuity_tick', '--count', str(count)] +
            _identity_flags(event, host), host
        ))
        if not tick:
            _record_hook_failure(helper, db, event, host)
            return None
        if tick.get('resume_required'):
            text = ('PROJECT MEMORY RECOVERY REQUIRED. Run memory_resume before another '
                    'project tool call; then reconcile the capsule with the workspace.')
            return _additional_context(name, text, host)
        if tick.get('checkpoint_due'):
            text = ('PROJECT MEMORY CHECKPOINT DUE: the configured five-tool semantic '
                    'gap is exhausted. Create a semantic checkpoint before broad or '
                    'high-output work continues.')
            return _additional_context(name, text, host)
        return None

    if name in ('PreCompact', 'PostCompact'):
        phase = 'pre' if name == 'PreCompact' else 'post'
        trigger = str(event.get('trigger') or 'unknown').lower()
        if trigger not in ('manual', 'auto'):
            trigger = 'unknown'
        event_path = summary_path = None
        try:
            event_path = _private_temp(
                root, '.hook-event-', '.json', _safe_event(event, host), helper=helper
            )
            argv = ['compaction_event', '--phase', phase, '--trigger', trigger,
                    '--from-json', event_path]
            if phase == 'post' and isinstance(event.get('compact_summary'), str):
                summary_path = _private_temp(
                    root, '.compact-summary-', '.txt', event['compact_summary'][:200000], helper=helper
                )
                argv += ['--compact-summary-file', summary_path]
            result = _json_result(_run(helper, db, argv, host, timeout=15))
            if not result:
                _record_hook_failure(helper, db, event, host)
                return None
            if result.get('manual_block_recommended'):
                if host == 'codex':
                    return {'continue': False, 'stopReason': BLOCK_REASON}
                if host == 'claude-code':
                    return {'decision': 'block', 'reason': BLOCK_REASON}
                return None
            return None
        finally:
            _remove(event_path)
            _remove(summary_path)

    return None


def main(argv=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--host', default='portable')
    args, _ = parser.parse_known_args(argv)
    # 6.6.0: hooks stay fast; housekeeping jobs never run inside a hook process.
    # Restored afterwards so an in-process caller (a test, a wrapper) is unaffected.
    previous = os.environ.get('PROJECT_MEMORY_HOOK_PROCESS')
    os.environ['PROJECT_MEMORY_HOOK_PROCESS'] = '1'
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict):
            return 0
        output = _handle(event, args.host)
        if output:
            print(json.dumps(output, sort_keys=True, ensure_ascii=os.name == 'nt'))
        # 6.6.8 (F61): after the answer is written; a detached start that adds no wait.
        try:
            sys.stdout.flush()
        except (OSError, ValueError, AttributeError):
            pass
        _kick_background()
    except Exception as exc:  # fail open: compaction and tools must never be stranded
        _OUTCOME.clear()
        _OUTCOME.update(code='fail_open', error_code=type(exc).__name__[:64], output='none')
        _debug(exc)
    finally:
        _write_outcome()
        if previous is None:
            os.environ.pop('PROJECT_MEMORY_HOOK_PROCESS', None)
        else:
            os.environ['PROJECT_MEMORY_HOOK_PROCESS'] = previous
    return 0


if __name__ == '__main__':
    sys.exit(main())
