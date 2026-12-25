# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""A tiny global hook dispatcher. All memory behavior stays project-local."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

# Bounded, content-free reasons a registered project's hook did not run here.
REMEDIES = {
    'helpers_changed': 'Open Project Memory Setup and choose Check setup for this project: its helpers changed since Setup verified them.',
    'legacy_plugin': 'A legacy Project Memory plugin is enabled for this project. Review its activation plan in Setup.',
    'local_hook': 'Project Memory hooks are not running here: this project has older Project Memory hook entries of its own, so the global hooks stand down. Run Project Memory Setup (Install / update; for Codex then Allow Project Memory) to replace them.',
    'global_hook': 'Another Project Memory global hook is configured. Review host hook settings in Setup.',
}


def note(data, root, host, event, outcome, reason=None, exit_code=None):
    """Record what the dispatcher did for an activated project (never prompt content).

    Runs keep the existing per-host observation. A deferral or refusal is kept apart
    (diagnostics must not count it as hook activity) and mirrored into the project's
    runtime folder so the project's own health check can explain silent hooks.
    """
    from pmsetup.system import atomic_write
    key = hashlib.sha256(str(root).encode()).hexdigest()
    record = {"host": host, "event": event if isinstance(event, str) and len(event) <= 64 else None,
              "at": time.time(), "outcome": outcome, "project_sha256": key, "scope": "dispatcher_observation_only"}
    if outcome == "ran":
        record["exit_code"] = exit_code
    else:
        record.update(reason=reason, remedy=REMEDIES.get(reason))
    local = root / "project_memory/runtime/hook-dispatcher.json"
    try:
        if outcome == "ran":
            atomic_write(data / "hook-observations" / host / (key + ".json"), json.dumps(record).encode())
            for stale in (data / "hook-deferrals" / host / (key + ".json"), local):
                if stale.is_file() and not stale.is_symlink():
                    stale.unlink()
        else:
            atomic_write(data / "hook-deferrals" / host / (key + ".json"), json.dumps(record).encode())
            if local.parent.is_dir() and not local.parent.is_symlink():
                atomic_write(local, json.dumps(record).encode())
    except Exception:
        pass


def session_root(host, cwd):
    """The folder whose project helper handles this hook (6.6.3).

    Claude Code's hook `cwd` follows every `cd` its shell makes, into a subfolder or
    into another project, while CLAUDE_PROJECT_DIR stays at the folder the session
    started in (the status line uses the same folder). When that folder holds a
    project helper, every hook of the session goes to it, so one `cd` no longer
    silences the hooks and a chat never splits across projects. Otherwise, and for
    every other host, `cwd` must be the project's top folder exactly, as before.
    Registration and helper checks in main() still decide whether the hook may run.
    """
    started = os.environ.get("CLAUDE_PROJECT_DIR")
    if host == "claude-code" and started and Path(started).is_absolute():
        session = Path(started).resolve()
        if (session / "project_memory/scripts/continuity_hook.py").is_file():
            return session
    return Path(cwd).resolve()


# Claude Code hands some of its own notices to the prompt hook as if the person had typed them: <task-notification>
# blocks (a background task finished, a monitor event; each starts with <task-id> and carries a <summary>), and
# messages from another agent of the same session (a subagent's hand-back: the line "Another Claude session sent a
# message:", one <agent-message from="..."> block, then Claude Code's own one-line paragraph that starts
# 'That "other Claude session" is an agent'). Their outcomes go to a ring of their own ("HostNotice"), so Setup's
# message counts and the watcher's message rules never count them as the person's. The project's engine decides the
# same way (memory_v65_adapter_claude_code.host_notice) and records no input notice for them. A prompt with anything
# else in it is the person's.
HOST_NOTICE_RING = 'HostNotice'
_NOTICE_BLOCK = re.compile(r'<task-notification>(.*?)</task-notification>', re.S)
_AGENT_UNIT = re.compile(r'Another Claude session sent a message:[ \t]*\n?\s*<agent-message from="[^"<>\n]{1,200}">(.*?)'
                         r'</agent-message>(?:\s*That ["\u201c]other Claude session["\u201d] is an agent[^\n]{0,1500})?'
                         r'(?=\s*(?:Another Claude session sent a message:|<task-notification>|\Z))', re.S)


def host_notice(prompt):
    """True when this prompt is only Claude Code's own notices. Nothing of the prompt is kept."""
    if not isinstance(prompt, str) or not prompt or len(prompt) > 262144:
        return False
    text, at, found = prompt.strip(), 0, False
    while at < len(text):
        rest = text[at:]
        if rest.startswith('<task-notification>'):
            block = _NOTICE_BLOCK.match(rest)
            inner = block.group(1).strip() if block else ''
            if (not block or not inner.startswith('<task-id>') or '</task-id>' not in inner or '<summary>' not in inner
                    or '<task-notification>' in inner):
                return False
        elif rest.startswith('Another Claude session sent a message:'):
            block = _AGENT_UNIT.match(rest)
            if not block or '<agent-message' in block.group(1):
                return False
        else:
            return False
        found = True
        at += block.end()
        while at < len(text) and text[at].isspace():
            at += 1
    return found


def _dispatcher_outcome(host, status, error_code):
    """6.6.8 (F57): an early exit that names no project yet (host-level ring), best effort."""
    try:
        from pmsetup.hook_outcomes import Ring
        data = Path(__file__).resolve().parent.parent.parent.parent
        Ring(data, host, '_dispatcher', 'unknown').record(status=status, error_code=error_code)
    except Exception:
        pass


def openclaw_output(text):
    """The answer shape Project Memory's OpenClaw plugin reads (it hands `context` to the model)."""
    return {"openclaw": {"format": 1, "context": text}}


def with_place_line(stdout, state, project, host=None):
    """7.3.0: a new chat is told which memory it uses and its family, in one line before the engine's
    own notice ("Memory: Project Memory, inside Codex."). Display only: anything unexpected leaves the engine's reply
    exactly as it was."""
    try:
        from pmsetup.families import family, place_line
        line = place_line(state, project)
        if not line:
            return stdout
        line = "Project Memory for this chat. " + line
        if family(state, project):
            line += " Search this project's own memory first, then its family with memory_family_search."
        text = stdout.decode("utf-8").strip()
        if host == "openclaw":
            # The OpenClaw plugin's answer: {"openclaw": {"format": 1, "context": ...}}
            reply = json.loads(text) if text else openclaw_output("")
            inner = reply.get("openclaw") if isinstance(reply, dict) else None
            context = inner.get("context", "") if isinstance(inner, dict) else None
            if not isinstance(context, str) or inner.get("format") != 1 or "revise" in inner:
                return stdout
            inner["context"] = line + ("\n" + context if context else "")
            return (json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8")
        reply = json.loads(text) if text else {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ""}}
        inner = reply.get("hookSpecificOutput") if isinstance(reply, dict) else None
        context = inner.get("additionalContext", "") if isinstance(inner, dict) else None
        if not isinstance(context, str) or inner.get("hookEventName") != "SessionStart":
            return stdout
        inner["additionalContext"] = line + ("\n" + context if context else "")
        return (json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8")
    except Exception:
        return stdout


def _watch(data, host, root, registered, key, name, event, state):
    """7.5.0: the live rule watcher's Setup half, after this hook's answer is written.
    Reads outcome rings and the project's facts file, writes only under <data>/watch; never changes the answer."""
    if os.environ.get("PROJECT_MEMORY_WATCH", "").strip().lower() in ("0", "false", "off", "no"):
        return
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    try:
        from pmsetup import watcher
        watcher.after_hook(data, host, root, registered, key, name, event, state)
    except Exception:
        pass


def main():
    p = argparse.ArgumentParser(); p.add_argument("--host", required=True); args = p.parse_args()
    raw = sys.stdin.buffer.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        # 6.6.8 (F57): no longer silent; a huge tool output is skipped and recorded.
        _dispatcher_outcome(args.host, 'skipped', 'InputTooLarge')
        return 0
    try:
        event = json.loads(raw)
        if args.host == "claude-code":
            # 7.2: Claude Code itself only. Cursor, Copilot, Grok Build and Devin can run
            # Claude Code's hooks with their own events; those are ignored quietly (pmsetup/host_identity.py).
            from pmsetup.host_identity import claude_code_issue
            if claude_code_issue(event):
                _dispatcher_outcome(args.host, 'skipped', 'not_claude_code')
                return 0
        if args.host == "openclaw":
            # 7.7.0: only Project Memory's own OpenClaw plugin calls this (pmsetup/openclaw_identity.py); the event
            # carries identity and numbers, never message text.
            from pmsetup.openclaw_identity import openclaw_issue
            if openclaw_issue(event):
                _dispatcher_outcome(args.host, 'skipped', 'not_openclaw')
                return 0
        cwd = event.get("cwd") or event.get("working_directory")
        if not cwd or not Path(cwd).is_absolute():
            return 0
        root = session_root(args.host, cwd)
        script = root / "project_memory/scripts/continuity_hook.py"
        if not script.is_file():
            # 7.6.0 (F3): a chat whose project was moved away is told once where it went.
            try:
                from pmsetup.moved import notice, hook_output
                text = notice(Path(__file__).resolve().parent.parent.parent.parent, args.host, cwd, event)
                if text:
                    print(json.dumps(openclaw_output(text) if args.host == "openclaw"
                                     else hook_output(event.get('hook_event_name', ''), text)))
            except Exception:  # noqa: BLE001 - a notice never changes what the hook does
                pass
            return 0
        from pmsetup.system import read_json
        release = Path(__file__).resolve().parent.parent
        data = release.parent.parent
        state=read_json(data/'installation.json');projects=state.get('projects',{})
        keys=[key for key in projects if os.path.normcase(key)==os.path.normcase(str(root))]
        matches=[projects[key] for key in keys]
        if len(matches)!=1 or args.host not in matches[0].get('hosts',[]):
            print('Project Memory: activate this project with the setup prompt before enabling its global hooks.',file=sys.stderr)
            return 0
        name = event.get('hook_event_name','')
        # 6.6.8 (F57): one content-free outcome per call, written before the engine starts.
        from pmsetup.hook_outcomes import Ring, engine_result, project_key, ring_path, CHILD_LIMIT_S
        key = project_key(keys[0])
        apps_own_notice = args.host == "claude-code" and name == "UserPromptSubmit" and host_notice(event.get("prompt"))
        ring = Ring(data, args.host, key, HOST_NOTICE_RING if apps_own_notice else name,
                    event.get('session_id') or event.get('thread_id'))
        from pmsetup.engine_trust import verify_helpers
        # Helpers must equal Setup's record, or exactly this installed release's
        # helpers (a verified upgrade after activation). Anything else never runs.
        if verify_helpers(script.parent, matches[0].get('engine_scripts',{}), release) is None:
            print('Project Memory: the project helper changed; re-verify it through setup before running hooks.',file=sys.stderr)
            note(data, root, args.host, name, "refused", "helpers_changed")
            ring.record(status="refused", error_code="helpers_changed")
            _watch(data, args.host, root, keys[0], key, name, event, state)
            return 0
        from pmsetup.legacy import active_project_plugins, local_hook_present, existing_global_hook_present
        from pmsetup.system import Locations
        loc=Locations.current(data=data)
        if active_project_plugins(loc,root,args.host):
            print('Project Memory: a legacy plugin is enabled for this project. Review its activation plan before switching hooks.',file=sys.stderr)
            note(data, root, args.host, name, "deferred", "legacy_plugin")
            ring.record(status="deferred", error_code="legacy_plugin")
            _watch(data, args.host, root, keys[0], key, name, event, state)
            return 0
        # Entries naming a deleted interpreter or script cannot run; they are ignored.
        if local_hook_present(root,args.host,name):
            print('Project Memory: hooks are not running here. This project has older Project Memory hook entries of its own; run Project Memory Setup to replace them.',file=sys.stderr)
            note(data, root, args.host, name, "deferred", "local_hook")
            ring.record(status="deferred", error_code="local_hook")
            _watch(data, args.host, root, keys[0], key, name, event, state)
            return 0
        if existing_global_hook_present(loc,args.host,name,state):
            print('Project Memory: an existing global memory hook is configured. The new dispatcher defers to avoid a second memory call; review host execution.',file=sys.stderr)
            note(data, root, args.host, name, "deferred", "global_hook")
            ring.record(status="deferred", error_code="global_hook")
            _watch(data, args.host, root, keys[0], key, name, event, state)
            return 0
        # Compiled helpers come only from a private cache, never from a project's own
        # __pycache__ (an unchecked .pyc there would bypass the helper verification).
        env = dict(os.environ, MEMORY_DIRECT_IO="1", PYTHONPYCACHEPREFIX=str(data / "hook-runtime" / "pycache"))
        env.pop("PYTHONDONTWRITEBYTECODE", None)
        # 7.1: the events Setup registered for this app, so the project's status lists only the
        # events that arrive here (a plugin's own hooks register more). Display only; never stops a hook.
        try:
            from pmsetup.integrations import EVENTS
            env["PROJECT_MEMORY_REGISTERED_EVENTS"] = ",".join(EVENTS.get(args.host, []))
        except Exception:
            env.pop("PROJECT_MEMORY_REGISTERED_EVENTS", None)
        ring.record()
        result_file = data / "hook-runtime" / "outcomes" / (ring.entry["id"] + ".json")
        try:
            result_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            env.update(PROJECT_MEMORY_HOOK_OUTCOME_FILE=str(result_file), PROJECT_MEMORY_HOOK_OUTCOME_ID=ring.entry["id"],
                       PROJECT_MEMORY_HOOK_PROMPT_RING=str(ring_path(data, args.host, key, "UserPromptSubmit")))
        except OSError:
            pass
        try:
            # 6.6.8 (F57): stop a slow engine ourselves, inside the host's own limit (Setup writes
            # "timeout": 20), so the stop is recorded instead of the host killing us silently.
            child = subprocess.run([sys.executable, str(script), "--host", args.host], input=raw,
                                   cwd=root, env=env, capture_output=True, timeout=CHILD_LIMIT_S)
        except subprocess.TimeoutExpired:
            ring.record(status="timeout", timeout=True, error_code="TimeoutExpired", **engine_result(result_file))
            raise
        except Exception as error:
            ring.record(status="error", error_code=type(error).__name__)
            raise
        ring.record(status="ok" if child.returncode == 0 else "error", exit_code=child.returncode,
                    stdout_bytes=len(child.stdout), **engine_result(result_file))
        if name == "SessionStart" and child.returncode == 0:
            # 7.3.0: one line in front (which memory, its family); the engine's own text follows unchanged
            sys.stdout.buffer.write(with_place_line(child.stdout, state, keys[0], args.host))
        else:
            sys.stdout.buffer.write(child.stdout)
        sys.stderr.buffer.write(child.stderr)
        # A bounded observation, not a certification or current-input attestation.
        # Never retain prompt content or arbitrary event data.
        note(data, root, args.host, name, "ran", exit_code=child.returncode)
        _watch(data, args.host, root, keys[0], key, name, event, state)
    except Exception as error:
        print("Project Memory hook deferred: " + type(error).__name__, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
