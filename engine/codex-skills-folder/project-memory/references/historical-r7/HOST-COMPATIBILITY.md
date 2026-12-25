# 6.1 routing note

For schema 7 use API-6.1.md in the skill references. The retained material below describes schema-6 compatibility. It does not authorize migration or certify native hooks for this candidate.

# Host Compatibility — Project Memory v6.0.4

Always confirm the effective mode with `memory_db.py ... version` or
`continuity_status`. Documentation describes capability; runtime output describes what
is active for this project.

## Selected verification baseline

The native-hook API baseline inherited from v6.0.2 is:

- **Claude Code 2.1.170** — plugin manifest validated with
  `claude plugin validate --strict`; Claude hook events use the documented exec-form
  `command` plus `args` contract.
- **Codex CLI 0.147.0-alpha.6.5** — local marketplace, `.codex-plugin/plugin.json`,
  `${PLUGIN_ROOT}`, `commandWindows`, hook trust, and the six packaged lifecycle events
  are the selected native baseline.
- **Claude Desktop Cowork** — `portable-policy`; no deterministic native compaction
  event is claimed.

Older or different builds are supported through capability detection. They remain
usable in `portable-policy` or `shell-only`; they are not reported as `native-hooks`
unless the host actually loads the hook package. Version age alone never proves that
hooks are enabled or trusted.

Each native event writes a host-specific heartbeat to the continuity database. A
standalone `version`, `status`, or `continuity_status` call reports `native-hooks` only
from a live hook environment or a heartbeat seen within the last 24 hours. It also
reports the source, last-seen timestamp, last event, age, and freshness. Stale evidence
falls back to `portable-policy` for Cowork or `shell-only` elsewhere.

| Host | Adapter mode | Compaction events | Recovery injection | Tool-gap counter | Limitation |
|---|---|---|---|---|---|
| Codex at or above the selected tested baseline with trusted plugin hooks | `native-hooks` | `PreCompact`, `PostCompact` | `SessionStart` compact source and prompt fallback | `PostToolUse` | Plugin hooks are skipped until reviewed and trusted; older releases may expose fewer events. |
| Claude Code at or above the selected tested baseline with plugin hooks | `native-hooks` | `PreCompact`, `PostCompact` | `SessionStart` compact source and prompt fallback | `PostToolUse` / `PostToolBatch` | Automatic compaction must never be blocked; post summary is hash-only by default. |
| Claude Desktop Cowork | `portable-policy` | No universal native guarantee | Boot and prompt policy run `continuity_status` / `resume` | Agent-enforced | The selected workspace changes per task; missing `memory_*` tools is normal when only the embed bridge is installed. |
| Standalone skill or AGENTS fallback | `shell-only` | Manual command only | Boot policy | Agent-enforced | Continuity correctness depends on following the five-tool policy. |

## Native hook behavior

The packaged adapter is dependency-free and fail-open. It forwards only host/session,
agent, trigger, transcript pointer, and compact-summary metadata; it never forwards full
prompts, tool inputs, tool output, or transcripts. A continuity lock failure writes a
private pending emergency snapshot where possible and never strands automatic
compaction.

On `SessionStart`, the v6.0.4 adapter may attempt a quiet stale-only durable INDEX
refresh. Failure remains fail-open, but injected recovery context explicitly says the
INDEX is untrusted and directs the agent to durable SQLite plus `refresh_index`.

Codex requires users to review and trust non-managed plugin hooks after installation or
after the hook definition changes. Use `/hooks` to inspect that state. The package
includes both macOS/Linux and Windows hook commands.

Claude Code loads `hooks/hooks.json` from the plugin. The platform package selects
`python3` on macOS/Linux or `python` on Windows. `PreCompact` manual blocking is disabled
by default; automatic compaction remains fail-open regardless.

When the optional manual guard is enabled and no semantic checkpoint exists, Codex
receives `{"continue":false,"stopReason":"..."}` while Claude Code receives
`{"decision":"block","reason":"..."}`. Unknown hosts emit no blocking JSON.
Automatic `PreCompact`, every `PostCompact`, and all helper-failure paths remain
fail-open. Codex advertises six registered events and intentionally excludes
`PostToolBatch`; Claude Code advertises its seven registered events.

## Manual checkpoint identity

Use the bundled `project_memory/scripts/checkpoint.sh` or `checkpoint.ps1` front door.
With fresh native-hook state, it binds only when exactly one compatible live host session
can be established. Multiple plausible sessions produce an `identity_ambiguous` failure;
missing required native identity produces `identity_required`. Both fail atomically
without creating a new `portable:` chain. Shell-only and portable-policy operation keep
their explicit safe fallback when no fresh native session overlaps them.

The Windows package is not physically verified merely because its source matches the
Mac/Linux package. Its release report, PowerShell front door, native hook delivery,
SQLite locking, and final archives remain pending until the 87-test suite and verifier
run on physical Windows.

## Fallback behavior

When native hooks are absent, disabled, untrusted, or too old:

1. Run durable boot and `continuity_status` at conversation start.
2. Run `resume` before project work when the marker is set.
3. Checkpoint after scope changes and discoveries, before broad or risky work, and no
   later than five tool calls after the prior durable save or checkpoint.
4. Before manual compaction, create a checkpoint and record a `pre` event if the host
   allows shell commands.
5. Do not claim automatic compaction coverage.

The mode names are exact: `native-hooks`, `portable-policy`, and `shell-only`.

## Package self-check

From the outer distribution folder, run:

```bash
python3 VERIFY-PACKAGE.py --platform mac-linux
python VERIFY-PACKAGE.py --platform windows
```

This read-only check verifies all manifests, lifecycle event declarations, archive
contents, and byte identity of every packaged `memory_db.py`. It prints host versions
when the corresponding executables are available. It does not install or trust hooks.
