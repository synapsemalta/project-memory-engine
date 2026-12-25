# Deploying Project Memory v6.0.4

v6.0.4 adds session-bound checkpoint front doors and refuses ambiguous native identity
without writing a parallel `portable:` checkpoint chain. Durable schema v6, continuity
schema v1, INDEX format 2, FTS behavior, and existing embedding vectors remain unchanged. Native
availability is remembered through a 24-hour heartbeat; stale heartbeats fall back
rather than claiming hooks indefinitely.

## Adapter modes

| Environment | Expected mode | Native continuity |
|---|---|---|
| Claude Code with this plugin and enabled hooks | `native-hooks` | Pre/post compaction, prompt/session recovery, tool counter |
| Cowork / Claude Desktop selected workspace | `portable-policy` | Agent-enforced checkpoints and boot resume; no universal compaction hook guarantee |
| Standalone skill | `shell-only` | Manual policy and commands |
| Root-allowlisted direct MCP server | Native mechanism plus host policy | Shell-equivalent durable, INDEX, and continuity tools; hooks still depend on host |

The mode is reported by `version` and `continuity_status`. Do not infer it from the
package name.

Manual checkpoints must use `project_memory/scripts/checkpoint.sh` on macOS/Linux or
`project_memory/scripts/checkpoint.ps1` on Windows. An identity ambiguity is a safe
non-write failure; do not bypass it with the raw helper or a guessed session ID.

## Requirements

- Python 3.9+ for the helper and hook.
- `uv` / `uvx` only for the optional bridge and direct MCP server.
- Ollama only for optional local tier-2 retrieval.

## Cowork / Claude Desktop

1. Run Project Memory Setup on the Mac or Windows host, select the project and
   **Claude Cowork**. Setup writes `project-memory-cowork.zip` (its **Show plugin
   ZIP** button reveals it). Do not attach `project-memory-codex.plugin`: that is
   the Codex plugin, and older releases used a similar name for Cowork.
2. In Claude, remove any older Project Memory plugin, upload the Cowork ZIP and
   approve its connector, then fully restart the app.
3. Start a new Cowork task and choose its project folder in the normal folder picker.
4. Ask to search or save project memory; the connector runs on the host, never in the VM.

There is deliberately no permanent project-root prompt. Seeing `embed_status` and
`embed_texts` without `memory_*` tools is expected. The skill follows the selected
workspace through its shell. Native hook claims are not made in Cowork; use
`portable-policy`.

## Claude Code

For a permanent installation, add the outer distribution's bundled local marketplace:

```bash
claude plugin marketplace add "/ABS/PATH/claude-plugin-folder"
claude plugin install project-memory@project-memory-local
```

For a session-only validation or portable run:

```bash
claude --plugin-dir "/ABS/PATH/project-memory-claude-code.zip"
```

Then verify:

```bash
claude plugin list
claude mcp list
```

Use `/hooks` to confirm `SessionStart`, `UserPromptSubmit`, `PostToolUse`,
`PostToolBatch`, `PreCompact`, and `PostCompact`. The adapter calls `python3` in the
macOS/Linux package and `python` in the Windows package. Hooks act only on an existing,
consent-upgraded v6 project and always fail open around automatic compaction.

## OpenAI Codex

Use the separate `codex-plugin-folder/project-memory` package supplied beside this
Claude plugin. It uses the official `.codex-plugin/plugin.json` and `hooks/hooks.json`
layout. After enabling it, open `/hooks` and explicitly review/trust the non-managed hook
definition. The AGENTS snippet and installed skill folder remain the manual fallback.

## Optional direct memory MCP server

The plugin does not auto-start the direct server because it requires a stable explicit
allowlist, while selected workspaces can change per task.

```bash
uvx --from /ABS/PATH/mcp-server project-memory-server \
  --root /ABS/PATH/my-project --selftest
```

Remove `--selftest` for stdio operation. Repeat `--root` for multiple stable projects.
The server fails closed without a root, resolves `realpath`, rejects path escapes, uses
WAL by default, and exposes continuity and durable INDEX tools plus the existing
durable history tools.

## Consent-gated project upgrade

The package never upgrades a project automatically. For an older v6 project, ask
exactly:

> Upgrade this project's Project Memory helper to v6.0.4? It adds session-bound checkpoint front doors, refuses ambiguous native-session identity instead of silently filing work under `portable:`, and adds detection plus explicit recovery for stranded checkpoints. Durable schema stays 6; continuity schema stays 1; INDEX format 2, search, and existing embeddings remain unchanged. Backups are taken first.

For a pre-v6 project, ask:

> Upgrade this project's memory system to v6.0.4? It adds compaction-safe, session-bound working checkpoints plus a failure-safe durable INDEX projection, upgrades durable schema additively to 6, and takes backups before changing anything.

After yes, refresh `memory_db.py`, `continuity_hook.py`, `checkpoint.sh`, and
`checkpoint.ps1`, preserving executable permission on the shell front door, then run
`upgrade`. The patch creates `memory.sqlite.pre-v6.0.4.bak` plus the continuity backup when present, preserves every
older backup and vector BLOB, migrates a meaningful State Snapshot, writes INDEX v2,
reports counts and vector identity, and runs full healthcheck. A pre-v6 path writes
`memory.sqlite.pre-v6.bak`. Explicit legacy INDEX policy is preserved; opt in to the
new defaults only with `upgrade --adopt-index-defaults`. Do not rebuild embeddings
merely for this upgrade.

## Verify

From the selected project:

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite version
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite continuity_status
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite healthcheck
```

Windows uses `python`. Expect skill 6.0.4, durable schema 6, continuity schema 1, INDEX
format 2 with `index_trusted: true`, effective INDEX policy, adapter mode, heartbeat
source/freshness, exact host capabilities, and both integrity checks.

## Troubleshooting

- `portable-policy` in Cowork is expected; do not reinstall merely because direct tools
  or native hooks are absent.
- If hooks are missing in Claude Code, inspect `/hooks`, plugin enablement, Python, and
  the exact platform package.
- A downgrade-guard refusal means the project helper is older than schema v6. Refresh
  the helper; never downgrade the DB to bypass it.
- Respect fresh `.lock` files. Preserve `.bak`, `.pre-vN.bak`, pending JSON, and
  quarantined journals until integrity and row counts are verified.
- Active cloud sync can create conflicted SQLite copies; pause sync or use a local
  project directory.
