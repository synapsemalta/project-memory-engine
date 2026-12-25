# 6.1 routing note

For schema 7 use API-6.1.md in the skill references. The retained material below describes schema-6 compatibility. It does not authorize migration or certify native hooks for this candidate.

# Continuity Guard Reference

Project Memory v6.0.4 keeps validated history and unfinished intent in separate SQLite
planes:

- `project_memory/memory.sqlite` — durable truth, schema v6, indexed and optionally
  embedded; it also owns the revisioned INDEX projection state, curated State Snapshot,
  and per-item INDEX policy.
- `project_memory/runtime/continuity.sqlite` — provisional working state, schema v1,
  never indexed or embedded directly.

`CURRENT.md` and files under `runtime/sessions/` are bounded generated projections. Do
not hand-edit them.

`INDEX.md` is a separate durable generated projection in format 2. Boot validates or
repairs it before it may be read. Never use continuity data or manual edits as its
authoritative State Snapshot.

## Commands

All commands derive the continuity path from the durable DB path:

```text
checkpoint.sh PAYLOAD_JSON TRIGGER [identity flags]
checkpoint.ps1 PAYLOAD_JSON TRIGGER [identity flags]
memory_db.py memory.sqlite resume [--format markdown|json] [--max-chars N]
memory_db.py memory.sqlite compaction_event --phase pre|post|recovered \
  --trigger manual|auto|unknown --from-json FILE
memory_db.py memory.sqlite promote_checkpoint --from-json FILE
memory_db.py memory.sqlite continuity_status
memory_db.py memory.sqlite refresh_projections --host HOST \
  --host-session-id SESSION --agent-id AGENT
memory_db.py memory.sqlite refresh_index [--force]
memory_db.py memory.sqlite set_index_snapshot --from-json FILE|--clear
```

The checkpoint front doors resolve and forward host/session/agent identity to the shared
helper. CLI `boot`, `status`, and every continuity-aware durable save accept
`--host HOST --host-session-id SESSION` with optional `--agent-id AGENT`. MCP
`memory_boot`, `memory_continuity_status`, and the corresponding durable-save tools use
`host`, `host_session_id`, and optional `agent_id`. Supply the host pair together. IDs
are assigned by the helper; never invent `CP-`, `SNAP-`, or `COMP-` IDs.

## Semantic checkpoint

Required fields are `objective`, `current_subtask`, `exact_next_action`,
`last_completed`, `user_constraints`, `working_files`, `evidence`,
`provisional_hypotheses`, `open_questions`, `active_task_ids`, and
`relevant_decision_ids`. Optional additive fields such as `success_criteria`,
`test_state`, `active_subagents`, and `notes` are preserved.

Required collection fields must be JSON lists. For optional `test_state`,
`active_subagents`, and `notes`, a non-empty scalar string safely becomes one list
item; null, omission, and an empty string become an empty list. Other scalar or object
types are rejected with the field name. Legacy v6.0 scalar strings are normalized only
in memory after the stored hash is verified; the original row and hash are not silently
rewritten.

The exact next action must be executable and specific. Evidence should contain short
conclusions, paths, symbols, commands, and test status—not full output. Unknown JSON
fields are tolerated for forward compatibility. Canonically identical checkpoint
content deduplicates for the same agent.

### Session identity safety

Under fresh native Codex or Claude Code hooks, an identity-less manual checkpoint must
bind to exactly one live host session. If no safe native identity can be established, or
more than one fresh native session is plausible, the checkpoint front door exits
non-zero without writing. It never silently creates a parallel `portable:` checkpoint
chain beside fresh native state.

Use `project_memory/scripts/checkpoint.sh` on macOS/Linux and
`project_memory/scripts/checkpoint.ps1` on Windows. Do not bypass an identity refusal by
calling the raw helper or guessing a session ID. Shell-only and portable-policy hosts
retain an explicit safe fallback when no fresh native session overlaps them.

Healthcheck reports a portable checkpoint that overlaps a fresh native session. Recovery
is explicit: first inspect `continuity_status` and the source checkpoint, then use the
public `rebind_checkpoint` command in dry-run mode. Applying a confirmed rebind clones
the verified checkpoint into the destination chain with an idempotent ledger link; it
does not rewrite or delete the original checkpoint.

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite \
  rebind_checkpoint --checkpoint-id CP-NNNN --host claude-code \
  --host-session-id SESSION --agent-id root --dry-run

python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite \
  rebind_checkpoint --checkpoint-id CP-NNNN --host claude-code \
  --host-session-id SESSION --agent-id root --confirm
```

Omitting both `--dry-run` and `--confirm` is also a dry run. Only `--confirm` writes.
The wrappers derive the database from `PROJECT_MEMORY_DB_PATH` when set and the Python
interpreter from `PROJECT_MEMORY_PYTHON`; otherwise they use the sibling helper and the
normal project-local database. Optional identity flags follow the two positional values.

### Durable-save identity and retry safety

Durable saves commit validated history before continuity finalization. If a CLI or MCP
save reports `"durable_committed": true` and `"retry_safe": false`, the requested
durable record already exists. Do not retry that save, because a second invocation may
duplicate it. Pass explicit identity on future saves and inspect `continuity_status`
for the intended host/session/agent before handling any checkpoint or resume state.

## Compaction lifecycle

`pre` links the latest semantic checkpoint, writes a bounded emergency snapshot, and
sets `resume_required`. If the continuity DB cannot be locked, the command writes a
private redacted JSON under `runtime/pending/` and exits fail-open so automatic
compaction can continue.

`post` increments the agent generation once. Re-delivering the same event reuses its
idempotency key and does not increment again. Vendor summaries default to hash-only
storage and never override the semantic checkpoint.

`resume` imports pending snapshots, verifies checkpoint hashes and durable pointers,
reconciles files and Git state, and returns a bounded capsule. Reading it does not clear
the marker. A later successful durable save clears the marker only for the same
generation.

Every successful checkpoint, resume, compaction transition, recovery save, and
promotion refreshes `resume_required.json`, `current.json`, and the correct root or
subagent Markdown projection from SQLite. If generated files disagree with SQLite,
`healthcheck` names the mismatch; run `refresh_projections` for that
host/session/agent. Never repair generated projections by hand.

The durable INDEX uses a different repair path: every semantic durable command marks
and refreshes it through the shared finalizer. If a committed mutation reports
projection failure, do not retry that mutation; run `refresh_index`. `rebuild_index` is
preview-only diagnostics.

## Durable State Snapshot

The sole curated source of `## State Snapshot` is the singleton `index_snapshot` row in
the durable database. Store 1-20 redacted bullets with
`set_index_snapshot --from-json FILE`, clear the row with `--clear`, or update it
atomically while closing a session with `end_session --snapshot-from-json FILE`.
Automatic refresh never overwrites a curated or migrated row. When none exists, INDEX
uses a meaningful generated fallback without storing it. Snapshot lag is an orientation
notice or warning, not permission to overwrite curated text.

## Promotion plan

Promotion requires explicit classifications and stable item keys:

```json
{
  "checkpoint_id": "CP-0042",
  "items": [
    {
      "item_key": "validated-fix",
      "kind": "step",
      "type": "implementation",
      "summary": "Added the validated overlap constraint",
      "details": "Split-shift and overnight regressions passed",
      "files": "scheduler/constraints.py",
      "tags": "scheduler,constraints,overlap,validation"
    }
  ]
}
```

Every item must carry 3-6 tags. Supported kinds are step, task, decision, and artifact.
The durable `checkpoint_promotions` ledger makes retries reuse IDs rather than duplicate
rows. Hypotheses, open questions, vendor summaries, and unverified output are never
automatically classified.

## Reconciliation authority

Recovery precedence is:

1. Current workspace files and Git state.
2. Validated durable memory.
3. The matching semantic checkpoint.
4. Emergency snapshot and vendor compact summary as advisory evidence only.

When a checkpointed file changed, disappeared, or moved outside the project, the
capsule changes the exact next action to reconciliation and prints
`RECONCILIATION REQUIRED`.

## Privacy

Never persist passwords, API keys, tokens, banking data, personal identity numbers,
private keys, cookies, or sensitive credentials. The helper recursively redacts
structured fields and representative credential patterns. It stores transcript path,
offset, and metadata only—not transcript content. Continuity needs no cloud service and
does not depend on embeddings.

## Recovery and diagnostics

Run:

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite continuity_status
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite healthcheck
```

A missing semantic checkpoint before compaction is a warning, not permission to invent
lost reasoning. A corrupt durable DB, stale unresolved journal, or invalid promotion
link is critical. Restore only the affected plane from its own backup.

`continuity_status` reports `hook_capabilities_source`, `hook_last_seen_ts`,
`hook_last_event`, `hook_heartbeat_fresh`, and, when calculable,
`hook_heartbeat_age_seconds`. A native heartbeat is fresh for 24 hours and refreshed by
every native event; stale heartbeats never keep `native-hooks` active indefinitely.

Set `continuity.enabled: false` to retain v5.5 durable behavior. New continuity commands
become clear no-ops; durable saving and retrieval remain unchanged.

## Checkpoint ownership in 6.0.4 revision 2

An idempotency key already owned by another host session or agent returns
`OWNER_MISMATCH`, even for an identical payload. The rejected operation rolls back
incidental owner changes and does not move either checkpoint head or chain. Retry
only a request belonging to the same owner with the same payload to deduplicate it.
No new continuity schema or cross-session ownership transfer is introduced.
