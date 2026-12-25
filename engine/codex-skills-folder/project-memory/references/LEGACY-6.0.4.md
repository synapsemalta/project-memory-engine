---
name: project-memory
description: >
  Persistent project memory and compaction-safe continuity system (SQLite + markdown)
  with semantic checkpoints, bounded resume capsules, hybrid ranked retrieval, FTS5,
  save-time tags, and optional local embedding vectors.
  ALWAYS run detection at conversation start. If project_memory/ exists in the workspace,
  boot immediately. If it does NOT exist, read the user's first message: only suggest setup
  if their task clearly spans multiple sessions (e.g. building a project, ongoing dev,
  complex workflows) — give a specific reason tied to their request. Stay quiet for one-off
  or simple tasks. Also trigger on mentions of "memory system", "project memory", "session
  boot", "resume where we left off", "search memory", "semantic search", or "memory upgrade".
---

# Project Memory System

> **v6.0.4 — Storage and save safety.** Preserve WAL and journal files for SQLite,
> take coherent online backups, refuse unsafe copy access to WAL databases, serialize
> cooperating helper connections with an OS-owned lock, and keep ordinary source saves
> and their FTS changes in one transaction. Failures report known or uncertain commit
> state. Corrupt continuity requires explicit recovery rather than automatic replacement.
> Durable schema 6, continuity schema 1, INDEX format 2 and existing vectors are preserved.
>
> **v6.0.3 — Session-bound checkpoints.** Manual checkpoints now go through bundled
> macOS/Linux and Windows front doors that bind to the live native host session when it
> is unambiguous. An identity-less checkpoint can no longer silently create a parallel
> `portable:` chain beside a fresh native session: ambiguous identity fails clearly,
> explicit portable-policy operation remains available, MCP uses the same resolver, and
> healthcheck reports suspicious overlap. Durable schema v6, continuity schema v1,
> INDEX format 2, FTS rows, embeddings, and existing checkpoint history are preserved.
>
> **v6.0.2 — Durable INDEX projection.** The durable database is schema v6, the
> separate continuity database remains schema v1, and `INDEX.md` is generated in format
> 2 from committed durable state. This release adds automatic failure-safe INDEX repair,
> durable State Snapshot and per-item visibility/group policy, atomic persistence, and a
> 100 / 120 / 150 target/review/maximum policy. Existing FTS rows, embedding vectors,
> continuity behavior, and fail-open automatic compaction are preserved.
>
> **v6.0 — Continuity Guard.** Durable project history remains in
> `project_memory/memory.sqlite`. Unfinished intent now lives separately in
> `project_memory/runtime/continuity.sqlite`, with generated session markers and a
> bounded `CURRENT.md`. Native Codex and Claude Code hooks record compaction lifecycle
> events when available; Cowork and older hosts use the same helper in portable-policy
> mode. Checkpoints are provisional and never enter durable search or embeddings unless
> explicitly promoted.
>
> v5.5's workspace-selected portable workflow, optional direct MCP server, embedding
> bridge, hybrid retrieval, backup and journal safety, downgrade guard, file drift,
> session summaries, and automatic durable saving are all preserved.

## Storage mode and recovery in 6.0.4

Use direct SQLite on a local filesystem with working OS locks. Configure **all** callers
for the same project, including CLI, native hooks and the optional MCP server, with
`MEMORY_DIRECT_IO=1`. On macOS/Linux use `export MEMORY_DIRECT_IO=1`; on PowerShell use
`$env:MEMORY_DIRECT_IO = '1'`. Set it in the environment that actually launches each
host; a terminal setting does not configure an already-running GUI app. The MCP server
already defaults to direct mode. CLI `--direct-io` overrides its default for one command.

The inherited CLI default remains copy mode for portability, but copy mode is now
restricted to an offline, rollback-journal database with no live journal state. It
refuses WAL databases with `UNSAFE_COPY_MODE`, even if the WAL is currently empty.
`--no-direct-io` on the server means an explicit copy request, not an automatic fallback.
Do not alternate modes or remove sidecars to bypass this refusal. FUSE, network mounts,
multi-host sharing and a distributed queue are not certified by this patch.

Stop old helper processes before switching a project to 6.0.4. Every cooperating 6.0.4
connection, including reads, holds a stable `<database>.io.lock` OS lock until close.
The OS releases ownership on process exit; the lock file itself stays in place and
must not be deleted. A busy owner produces `STORAGE_BUSY`. This conservative serialization
protects correctness and does not promise improved concurrency or throughput. It does
not coordinate external SQLite clients or older helpers.

Never rename, unlink or quarantine SQLite WAL, SHM or rollback-journal files during
normal operation. SQLite owns recovery. Backups use SQLite's online backup API, validate
the snapshot, and publish a standalone backup atomically. A corruption/open failure
preserves the affected database and sidecars and reports `RECOVERY_REQUIRED`; it does
not automatically restore a possibly older `.bak` or create a replacement database.
Stop all clients, preserve the complete database file set, inspect a separate recovery
copy, and obtain explicit approval before replacing the original with a verified backup.

Ordinary source saves roll back together with FTS when failure happens before commit.
If `durable_committed: true`, or `commit_state: unknown`, do not blindly retry.
`retry_safe: false` means inspect durable state and repair the failed projection or
continuity stage separately. MCP responses and unexpected CLI failure diagnostics identify commit state;
maintenance and cross-plane operations are not claimed to be one global transaction.
SQLite `synchronous=NORMAL` is unchanged: this is not a power-loss durability guarantee.

## Critical Continuity Contract (v6)

1. **Chat is disposable.** Durable history lives in `memory.sqlite`; unfinished intent lives in the continuity store.
2. **Recover before work.** When `resume_required` is set, run `resume` before reading broadly, editing, or calling project tools.
3. **Checkpoint the gap.** Never exceed five tool calls without a durable save or semantic checkpoint.
4. **Save before pressure.** Checkpoint before large outputs, broad searches, subagents, model changes, and risky operations.
5. **Do not promote guesses.** Hypotheses and compact summaries are provisional until explicitly validated and promoted.
6. **Workspace wins.** Reconcile the checkpoint against the current files and Git state before continuing.

## Which Front Door? (check this first)

The **currently selected workspace is always the project**. The plugin is machine-wide
policy, not a binding to one folder. Detection, initialization, upgrades, boot, saves and
searches all run against the `project_memory/` folder inside the workspace selected for
this task.

This skill works two ways, and the difference is only *how* commands run — never *what*
you do or when.

**At the start of every session, check whether `memory_*` MCP tools are available** (`memory_boot`, `memory_add_step`, `memory_search`, and so on).

- **Tools present → use the tools.** They run on the host with direct file access, real SQLite journaling, and a project-root allowlist. Prefer them over the shell for everything they cover.
- **No memory tools → use the shell commands** shown throughout this document in the
  currently selected workspace. This is the expected portable path in Cowork and the
  default anywhere a direct memory server has not been explicitly registered.
- **`embed_status` / `embed_texts` present without `memory_*` → normal.** The bridge is
  an independent semantic-search accelerator and deliberately needs no project-folder
  access. Use the shell for memory and the bridge for vectors; do not warn about a
  partial install, missing folder setting, or reinstall requirement.

Every command in this document maps one-to-one onto a tool:

| Shell command | MCP tool |
|---------------|----------|
| `boot` | `memory_boot` |
| `new_session` | `memory_new_session` |
| `add_step` | `memory_add_step` |
| `upsert_task` / `upsert_decision` / `upsert_artifact` | `memory_upsert_task` / `memory_upsert_decision` / `memory_upsert_artifact` |
| `search` | `memory_search` |
| `end_session` | `memory_end_session` |
| `healthcheck` | `memory_healthcheck` |
| `close_orphans` | `memory_close_orphans` |
| `refresh_index` | `memory_refresh_index` |
| `rebuild_index` | `memory_rebuild_index` |
| `set_index_snapshot` | `memory_set_index_snapshot` |
| `set_index_policy` | `memory_set_index_policy` |
| `reindex_fts` / `reindex_embeddings` | `memory_reindex` (`what: fts \| embeddings \| both`) |
| `upgrade` / `migrate` | `memory_upgrade` (consent-gated) |
| `checkpoint` | `memory_checkpoint` |
| `resume` | `memory_resume` |
| `compaction_event` | `memory_compaction_event` |
| `promote_checkpoint` | `memory_promote_checkpoint` |
| `continuity_status` | `memory_continuity_status` |

Tool arguments mirror the command flags exactly: `--tags "a,b,c"` becomes `tags: "a,b,c"`. Pass `project_root` when the server is registered with more than one project; omit it when there's only one.

For native-session disambiguation, CLI `boot`, `status`, and every
continuity-aware durable save accept `--host HOST --host-session-id SESSION`
with optional `--agent-id AGENT`. MCP `memory_boot`, `memory_continuity_status`,
and the corresponding durable-save tools accept `host`, `host_session_id`, and
optional `agent_id`. Supply host and host-session identity together; use an
explicit candidate when an ambiguity response asks for one.

**Nothing else changes.** The Golden Rule, tag discipline, query expansion, boot etiquette, the redaction rule and the retrieval tiers all apply identically through either door. `INDEX.md` is helper-owned and must never be edited by hand. Anything the tools don't cover — maintaining the other human-readable projections and session summaries — still uses ordinary file edits.

**One difference worth knowing:** the server will never upgrade or initialise a folder on its own. If `memory_boot` reports `needs_upgrade`, put its `consent_question` to the user as a yes/no question and only call `memory_upgrade(confirmed=true)` after they agree.

A persistent memory system that survives chat sessions and host compaction. Four rules
govern authority:

- **DB is truth.** All durable state lives in `project_memory/memory.sqlite`. If it's not in the DB, it didn't happen.
- **Continuity is provisional.** Unfinished intent lives in the separate continuity DB and must be reconciled before promotion.
- **INDEX is a generated map, not authority.** Trust `project_memory/INDEX.md` only after
  boot reports `index_trusted: true`; otherwise use durable SQLite output and repair with
  `refresh_index`.
- **Workspace wins.** The current files and Git state override stale checkpoint assumptions.

## Detection (every session, before anything else)

At the start of every new conversation, before doing any other work:

1. Check whether `project_memory/` exists in the user's workspace folder.
2. **If it exists:** Run the boot procedure immediately. Then greet the user with a brief status — what session they're resuming from, any active tasks, and the last thing that happened. Keep it to 2-3 sentences.
3. **If it does NOT exist:** Read the user's first message to understand what they need. Then decide:
   - **If the task looks like multi-session work** (building a project, ongoing development, iterative work, complex workflows, anything where losing context between chats would hurt): ask the user a clear yes/no question. In Claude, use AskUserQuestion so the choice is clickable — never just suggest it in prose. Example:

     Question: "I noticed this folder doesn't have project memory set up yet. Since you're building out a full app, I can set up persistent memory so I'll remember your tasks, decisions, and progress across sessions. Want me to set it up?"
     Options:
       - "Yes, set it up" → Run the initialization procedure from `references/init_guide.md`
       - "No thanks" → Proceed normally without memory, don't mention it again this session

   - **If the task is simple** (quick question, one-off task, single-session work): Stay quiet. Don't mention the memory system at all.

   The bar: "will this person genuinely lose track without it?" If in doubt, don't ask.

## Boot Procedure

Run these steps at session start when `project_memory/` exists:

1. Read `project_memory/config.yaml` — load project context and budget limits.
2. Read the critical continuity contract at the top of `project_memory/BOOT.md`.
3. Validate and load from DB **before reading INDEX**:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite boot
   ```
   Boot validates the durable schema and INDEX projection metadata, repairs a stale or
   missing v2 projection when safe, loads the latest session, recent steps, and
   in-progress tasks, flags stale open sessions, reports **file drift**, and prints the
   active retrieval tier plus `index_trusted`.
4. Read `project_memory/INDEX.md` only when boot reports `index_trusted: true`. When it
   is false, do not use the file for orientation; rely on boot's durable SQLite output
   and follow its `refresh_index` recovery instruction.
5. Run continuity status (or call `memory_continuity_status`):
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite continuity_status
   ```
   `boot` imports pending emergency snapshots. If status or the session marker reports
   `resume_required: true`, run `resume` **before any broad read, edit, or project tool**:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite resume
   ```
   Treat the capsule as provisional unfinished intent. Reconcile its working files and
   Git pointers; do not blindly replay it.
   Native-hook status is trusted only when it comes from the live hook environment or a
   persisted heartbeat seen within the last 24 hours. Stale heartbeat details remain
   visible, but the adapter falls back to `portable-policy` or `shell-only`.
6. React to what boot reports:
   - **INDEX untrusted after boot repair** → run `refresh_index` as directed (see the
     repair rule below). Never copy preview output into the file.
   - **File drift** → review the listed files, then log a `human_edit` step with `--files` listing them. Existing files get fresh hashes; deleted files are untracked, so an acknowledged deletion does not reappear forever. The generated top-level memory projections (`INDEX.md`, `TASKS.md`, `DECISIONS.md`, `CHANGELOG.md`) are deliberately excluded because the update procedure rewrites them after each DB step. Mention notable changes to the user in your greeting.
   - **Outdated schema, or "upgrade available"** → run the Boot Self-Upgrade flow (see below).
   - **`capabilities: tier 1`** → optionally offer the embedding setup (see Retrieval Tiers). Offer once, never nag.
7. Report the active task, last durable step, checkpoint ID, and exact next action in a
   brief greeting.
8. **Do NOT create a new durable session row yet.** Wait until the user's first
   meaningful action. Continuity inspection does not create a durable session row.

## Boot Self-Upgrade (old folders, one click)

The helper script lives *inside* each project (`project_memory/scripts/memory_db.py`), so a project folder can be running an older version than the skill you have installed. Boot tells you when that's the case.

**Trigger:** boot prints `Schema vN outdated`, reports missing continuity state, or the
project's script is older than the one in this skill bundle. Check explicitly with:

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite version
```

For an existing v6 project older than 6.0.4, ask this exact ONE yes/no question and wait:

> Upgrade this project's Project Memory helper to v6.0.4? It repairs SQLite journal, backup and save-failure handling, and refuses unsafe copy access to WAL databases. Direct mode must be configured consistently across clients. Durable schema stays 6; continuity schema stays 1; INDEX format 2, session-bound checkpoints, existing records and embeddings are preserved. Backups are taken first.
> Options: "Yes, upgrade" / "Not now"

For a pre-v6 project, ask this exact ONE yes/no question and wait:

> Upgrade this project's memory system to v6.0.4? It adds compaction-safe, session-bound working checkpoints plus a failure-safe durable INDEX projection, upgrades durable schema additively to 6, and takes backups before changing anything.
> Options: "Yes, upgrade" / "Not now"

**On yes**, run exactly this:

1. Copy `scripts/memory_db.py`, `scripts/continuity_hook.py`, `scripts/checkpoint.sh`,
   and `scripts/checkpoint.ps1` from this skill bundle over the matching project-local
   scripts. Preserve executable permission on `checkpoint.sh`.
2. Run the upgrade. A v6 patch writes `memory.sqlite.pre-v6.0.4.bak` and, when present,
   `runtime/continuity.sqlite.pre-v6.0.4.bak`. A pre-v6 durable upgrade writes
   `memory.sqlite.pre-v6.bak`. If configuration will change, it also preserves
   `config.yaml.pre-v6.0.4.bak`. The normal upgrade preserves all older backups,
   including `.pre-v6.0.2.bak`, and preserves any explicit INDEX
   policy—including a legacy `index_max_lines: 60`; use `--adopt-index-defaults` only
   after explicit opt-in to write 100 / 120 / 150. Both paths preserve older backups,
   migrate a meaningful existing State Snapshot, refresh INDEX v2 from SQLite, rebuild
   FTS only when out of sync, log exactly one maintenance step, and report row and
   vector-identity evidence:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite upgrade
   ```
3. **Do not run `reindex_embeddings` merely because of this upgrade.** Existing vector
   rows and BLOBs remain byte-for-byte unchanged. Only backfill genuinely missing
   vectors when the user previously enabled tier 2:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite reindex_embeddings
   ```
4. Report helper 6.0.4, durable schema 6, continuity schema 1, INDEX format 2 and trust,
   effective INDEX policy, adapter mode, backup paths, preserved row counts, and
   vector-identity hash in one compact result.

**On "Not now":** proceed at the old version and do not ask again this session.

**Downgrade guard.** If a project's DB is *newer* than the script (you're on an old machine, or an old script got copied in), every write command refuses with a clear message and exits non-zero. Read commands still work. Never work around this — copy the newer script in instead.

## Continuity Workflow

Durable saves record validated history. Semantic checkpoints record the unfinished gap
between durable saves. They are separate on purpose.

Create a checkpoint whenever scope or constraints change, after a significant discovery,
before a broad search or large output, before subagents or model changes, before risky
operations, when the native hook reports `checkpoint_due`, and before ending a response
with meaningful unfinished work. Never exceed five tool calls without either a successful
durable save or checkpoint.

Write a temporary JSON object with all required fields, then call `checkpoint`:

```json
{
  "payload_version": 1,
  "objective": "The concrete outcome",
  "current_subtask": "The exact active subtask",
  "last_completed": "The last verified completion",
  "exact_next_action": "One executable next action naming file or command",
  "active_task_ids": [],
  "relevant_decision_ids": [],
  "working_files": [{"path": "src/file.py", "symbols": ["function"], "state": "modified"}],
  "evidence": ["Short verified conclusion or test status"],
  "test_state": [],
  "provisional_hypotheses": ["Unverified ideas belong here"],
  "open_questions": [],
  "user_constraints": ["Non-negotiable constraints"],
  "active_subagents": []
}
```

Use the bundled front door rather than the raw helper checkpoint command. It forwards
the payload and trigger while resolving the correct host session safely:

```bash
bash project_memory/scripts/checkpoint.sh \
  /path/to/checkpoint.json significant_discovery
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File project_memory/scripts/checkpoint.ps1 `
  C:\path\to\checkpoint.json significant_discovery
```

When fresh native identity is ambiguous, the front door exits non-zero without writing
a checkpoint. Do not bypass that refusal with a raw `memory_db.py checkpoint` call or
guess a session ID. Explicit portable-policy use and checkpoint rebinding must be chosen
deliberately; see `references/CONTINUITY.md`.

Do not include full logs, full files, transcripts, environment dumps, or secrets. The
helper redacts structured secret fields and representative credential patterns before
persistence, but the agent must still minimize sensitive input.

`PreCompact` records a bounded emergency snapshot and sets the session marker.
`PostCompact` increments that agent's generation exactly once. Hooks are fail-open: an
unavailable continuity lock writes a private redacted pending JSON fallback and never
strands automatic compaction. Native-hook behavior and portable limitations are listed
in `references/HOST-COMPATIBILITY.md`.

After a marker, call `resume`. Reading the capsule records that it was read but **does not
clear the marker**. Reconcile changed or missing files and Git state. The marker clears
only after a successful durable save in the same generation.

Checkpoint content remains provisional. To promote validated items, supply stable
`item_key` values and 3-6 tags per item:

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite \
  promote_checkpoint --from-json /path/to/promotion-plan.json
```

Promotion is ledger-backed and retry-safe. Never infer accepted decisions from
`provisional_hypotheses`, `open_questions`, vendor compact summaries, or unverified test
output. See `references/CONTINUITY.md` for schemas, examples, recovery, and diagnostics.

## Retrieval Tiers (how search actually works)

| Tier | Mechanism | Needs | Notes |
|------|-----------|-------|-------|
| 0 | `LIKE` substring match | Python stdlib | Last resort. Always works. |
| 1 | **FTS5 full-text + your tags + query expansion** | Python stdlib | Default everywhere, including sandboxed environments. |
| 2 | **Tier 1 + local embedding vectors**, merged with Reciprocal Rank Fusion | A local Ollama-compatible endpoint, reachable directly **or** through the MCP embed bridge | Best recall. Optional. |

**Degradation is silent and automatic.** Endpoint unreachable → tier 1. FTS5 somehow unavailable → tier 0. Search never fails because a tier is missing, and the same database is readable at every tier. The `[search] tier ...` header line tells you which tiers answered.

**Offering tier 2 (once, never nagging).** If the capabilities line says tier 2 is unavailable *and* `meta.embed_setup_declined` is not set, you may offer — once per project, as a single yes/no question:

> "Want me to set up local semantic search? It installs Ollama and a ~600MB embedding model on your machine, all local, no cloud. Search works fine without it."
> Options: "Yes, set it up" / "No thanks"

- **On yes:** run `scripts/setup_embeddings.sh` (macOS/Linux) or `scripts/setup_embeddings.ps1` (Windows), or walk the user through `references/SETUP-EMBEDDINGS.md`. **Never install anything silently** — the script prints what it will install and requires confirmation.
- **On no:** record the decline so no future session asks again:
  ```bash
  python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite set_meta embed_setup_declined 1
  ```

Check tier 2 status any time with `probe_embeddings`. Configure it under `embeddings:` in `config.yaml` (`mode: auto|off|required`, `model`, `endpoint`, `vector_min_cos`).

## Tier 2 in a Sandbox: the Ferry

If your shell runs inside a sandboxed VM, it cannot reach the host's `localhost:11434` — `probe_embeddings` will report tier 2 unavailable even when the user has Ollama running perfectly well. MCP servers do not have that problem: they run on the host.

**Do you have the bridge?** Look for two MCP tools named `embed_texts` and `embed_status`. If they're absent, stop here — you're at tier 1, which is fine. Mention `mcp-bridge/REGISTER.md` only if the user asks about semantic search in this environment.

If they are present, call `embed_status` once at boot. When it reports `reachable: true`, you can ferry vectors across the sandbox boundary through a JSON file.

**Saving — catch up at a pause, one vector per bridge response.** Writing a step still
works normally; it just will not get a vector while the sandbox cannot reach Ollama.
Catch up at the end of a work block or during wrap-up. A 1024-dimension vector is large,
and asking the bridge to return several at once can exceed a client's tool-response
limit, so always complete this four-step loop one item at a time:

1. Ask the DB what's missing. It gives you the exact text to embed, so ferried vectors are interchangeable with locally-generated ones:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite pending_vectors --limit 1
   ```
2. Call `embed_texts` with the single item's `text` value.
3. Write `project_memory/.embed_ferry.json`, pairing that `kind`/`ref_id` with its vector:
   ```json
   {"model": "qwen3-embedding:0.6b", "dim": 1024,
    "items": [{"kind": "steps", "ref_id": "STEP-0042", "vector": [0.01, -0.02]}]}
   ```
   The `model` MUST match what `embed_texts` returned — vectors are keyed by model.
4. Store them. The ferry file is deleted afterwards:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite store_vectors \
     --from-json project_memory/.embed_ferry.json
   ```

Repeat steps 1-4 until `pending` is `0`. Never request several pending 1024-dimension
vectors in one `embed_texts` call merely to save round trips; response safety is more
important, and each stored vector is durable before the next iteration.

**Searching.** Embed the (expanded) query with `embed_texts`, write it as `{"model": ..., "query": [...]}` to the same path, then:

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite search "auth login jwt tokens" \
  --query-vector project_memory/.embed_ferry.json
```

The header will read `tier 2 (fts+vector[ferried] + RRF k=60)`. No network call is made from the sandbox.

**Judgement.** The ferry costs a tool call and a file write, so use it when it earns its keep: a batch of pending rows at a pause, or a search where tier 1 came up thin. Don't ferry a query the full-text index already answered well. If `embed_status` reports unreachable, say nothing and carry on at tier 1.

## The Golden Rule: Automatic Saving

**You must run the update procedure automatically after every meaningful action. The user should NEVER have to remind you to save.** This is the most important behavior of the entire skill.

Durable autosave and semantic checkpointing solve different problems. Save verified,
meaningful progress durably. Checkpoint unfinished intent whenever the five-tool gap or
a pressure trigger arrives. A checkpoint does not excuse delayed durable saving, and a
compact summary is never a durable save.

What counts as a meaningful action: completing a task or subtask, making a decision, creating or modifying a file, finishing a research step, changing direction, or any progress worth remembering next session.

Think of it like autosave in a video game — it happens in the background, the user doesn't think about it. If the user has to say "did you save that?" then the skill has failed.

**Drift check:** if you ever notice the last logged step is older than work you've already done this session, you've drifted — log a catch-up step immediately.

After every meaningful action, run the full update procedure below. Do this silently — don't announce "updating memory" every time. Just do it as part of your normal workflow.

## Tag Discipline (this is what makes search smart)

**Every step, task, decision, and artifact you save MUST carry 3-6 `--tags`.** This is not optional decoration — it is the mechanism that turns literal keyword search into something that behaves semantically, with zero dependencies.

The script does **not** generate tags. You do. That is the point: you already understand the work, so you are the one who can write down the words a future session might search for.

How to choose tags:

- **Synonyms and alternate vocabulary** for what you just did. Logged "wired up the login endpoint"? Tag `auth, login, jwt, tokens, security` — so a future search for "jwt" or "security" finds it even though neither word appears in the text.
- **Domain words** the user uses for this area of the project (`billing`, `onboarding`, `kelly-agreement`).
- **The artifact or subsystem** touched (`schema`, `api`, `pdf-export`).
- Lowercase, comma-separated, no spaces inside a tag (`file-drift`, not `file drift`).

Bad tags: restating the summary word-for-word, generic filler (`work`, `update`, `stuff`), more than ~6 tags.

## Query Expansion (the search-time half of the same trick)

**Before you call `search`, expand the query with synonyms.** The user asks "how do we handle passwords?" — search `password auth login credentials hashing bcrypt`, not `passwords`.

The engine tries all terms together first (precise), then falls back to any-term matching (broad), and ranks with BM25. Extra terms cost you nothing and buy recall. Run a second search with different vocabulary if the first comes up thin.

## Update Procedure

For every meaningful action, execute in this exact order:

A) If no session exists yet for this chat, create one first:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite new_session
   ```

B) Insert the step into the DB:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite add_step \
     --type "<type>" \
     --summary "<what happened>" \
     --details "<longer description if needed>" \
     --files "<comma-separated files changed>" \
     --tags "<3-6 topic words and synonyms>" \
     --task "<TASK-NNNN if applicable>" \
     --decision "<DEC-NNNN if applicable>"
   ```
   Valid types: `implementation`, `decision`, `task_update`, `reflection`, `human_edit`, `maintenance`, `session_summary`, `setup`.
   Passing `--files` also records content hashes, which powers next session's file-drift detection — always include the ordinary project files you touched. The helper ignores the four generated top-level memory projections (`INDEX.md`, `TASKS.md`, `DECISIONS.md`, `CHANGELOG.md`), so listing them is harmless but unnecessary.

C) If a task was affected. **IDs are assigned by the script — never invent one.** For a NEW task, omit `--id`; the script assigns and prints the next `TASK-NNNN`, which you use from then on:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite upsert_task \
     --status "in_progress" --summary "Task title" --tags "topic, synonym, area"
   ```
   For an EXISTING task, pass its id:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite upsert_task \
     --id "TASK-NNNN" --status "completed" --summary "Task title"
   ```

D) If a decision was made (same rule: omit `--id` for new, pass it for updates):
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite upsert_decision \
     --status "accepted" --summary "What was decided" --rationale "Why" \
     --tags "topic, synonym, area"
   ```

E) If a deliverable was produced (PDF, doc, deck, email draft, code file, anything the user would want to find later) — omit `--id` for new artifacts:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite upsert_artifact \
     --path "path/to/file" --description "What it is" --tags "topic, format, area"
   ```

F) Update `project_memory/TASKS.md` and/or `project_memory/DECISIONS.md` with human-readable entries. Timestamps in markdown files MUST use local time with UTC offset (e.g., `2026-02-12T03:52:00+01:00`), never raw UTC with Z suffix. If you only have a UTC timestamp from the DB, convert it before writing to markdown.

G) Append one timestamped line to `project_memory/CHANGELOG.md` (always local time with offset, never UTC/Z):
   `- [2026-02-12T14:30:00+01:00] STEP-NNNN | S-YYYYMMDD-HHMM | type | summary`

**Projection rule:** Never edit `INDEX.md` by hand. Every semantic durable mutation
marks and refreshes the projection under the same command. If refresh fails after the
DB commit, do not retry the semantic mutation; run the printed `refresh_index` recovery
command so an idempotency bug cannot duplicate durable work.

**Durable-commit retry rule:** Continuity finalization happens after the durable commit.
If a CLI or MCP save reports `"durable_committed": true` and `"retry_safe": false`,
do not repeat that save: its durable record already exists and retrying may duplicate
it. Use explicit identity on future saves, then inspect `continuity_status` for that
host/session/agent and handle continuity recovery separately.

**Lock rule:** Wait for the active owner on a lock or `STORAGE_BUSY` response. Never delete a live lock or the permanent `.io.lock` file. Resolve abandoned legacy locks only after verifying that every writer has stopped.

**Indexing and INDEX projection are automatic.** Every write updates the full-text
index in the same transaction. The shared finalizer writes INDEX v2 atomically.
In 6.0.4 revision 2, ordinary saves release storage before optional embedding provider
work, then recheck source/configuration before publishing a vector. Inspect
`follow_up.embedding` separately from source commit status. Work is best effort and
synchronous before response, with `durable_queue: false`; missing vectors require
separate repair. Embedding or projection failures never authorize repeating a known
committed source save. Promotion and explicit embedding maintenance remain separate
legacy paths; durable jobs are deferred to 6.1.

## Recall: Search Before Saying "I Don't Remember"

Boot only loads the last ~10 steps — but the DB remembers everything ever logged. Whenever the user references past work that isn't in your loaded context ("when did we...", "why did we choose...", "where's that file we made..."), or you're about to say you don't know or don't remember: **search first**, with an expanded query.

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite search "auth login jwt tokens session"
```

Options:

- `--in steps|tasks|decisions|artifacts|all` (default `all`)
- `--limit N` (default 20, applied per kind)
- `--tier auto|fts|like|vector` (default `auto` — use the others only for debugging)

Results are grouped by kind, ranked, and prefixed with a `[search] tier ...` header. Search covers summaries, details, rationale, tags, file lists, and artifact paths.

Only after **two** searches with different vocabulary come up empty may you tell the user the memory doesn't contain it.

## End-of-Session Procedure

Trigger this when any of these happen:
- User says **"end session"**, **"wrap session"**, **"wrap up"**, **"commit memory"**, or **"save and close"**
- User says goodbye or clearly wraps up
- You detect the conversation is ending naturally

Steps:
1. Promote any validated checkpoint content not already saved durably. Leave guesses
   provisional.
2. If meaningful work remains unfinished, write one final semantic checkpoint with a
   specific next action. If nothing remains, do not manufacture one.
3. Write a summary to `project_memory/SUMMARIES/YYYY-MM-DD_HH-MM.md` (max `summary_max_bullets` bullets from config).
4. Close the session in DB. When the durable orientation snapshot also needs updating,
   pass `--snapshot-from-json FILE` so session closure and snapshot storage share one
   transaction:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite end_session \
     --summary-path "SUMMARIES/YYYY-MM-DD_HH-MM.md"
   ```
5. Clear only obsolete markers for the closing host session; preserve markers owned by
   other active sessions.

If the session ends without an explicit wrap-up (user just stops chatting), the session stays open. That's fine — but they do accumulate, and healthcheck will keep flagging them. When it does, run `close_orphans` (see Maintenance) rather than closing them one by one.

## INDEX Repair Rule (Self-Healing)

Boot repairs a stale or missing INDEX v2 when it can acquire the durable lock. If boot
or healthcheck still reports an untrusted projection, run:

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite refresh_index
```

`rebuild_index` is diagnostics-only preview output. It prints a notice directing you to
`refresh_index`; never copy its stdout into `INDEX.md`, and never add a maintenance step
just to make a projection write stick. `refresh_index --force` is available for an
explicit clean rewrite.

If healthcheck reports the **FTS5 index out of sync** (e.g. rows were added by an older script):

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite reindex_fts
```

## Healthcheck

When the user asks to check the memory system, or if you suspect something is off, run:
```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite healthcheck
```

This verifies both planes: durable and continuity SQLite integrity, schema versions,
tables, checkpoint hashes and parent links, agent pointers, tool gaps, marker ownership,
compaction generation, pending emergency files, projection checksums and budgets,
promotion ledger links, permissions, locks, backups, retention, plus all existing FTS,
INDEX, journal, session, changelog, and file-drift checks. Report `OK`, `NOTICE`,
`WARNING`, and `CRITICAL` findings distinctly.

## Maintenance & Self-Protection

- **Backups:** every durable write refreshes `project_memory/memory.sqlite.bak` (the
  pre-write state). A v6-to-v6.0.4 patch additionally writes
  `memory.sqlite.pre-v6.0.4.bak` and, when present,
  `runtime/continuity.sqlite.pre-v6.0.4.bak`; pre-v6 durable upgrades use
  `memory.sqlite.pre-v6.bak`. Configuration changes preserve
  `config.yaml.pre-v6.0.4.bak`. Continuity writes maintain
  `runtime/continuity.sqlite.bak`. Preserve every older `.pre-vN.bak`, including
  v6.0.2 patch backups. If healthcheck
  reports corruption, restore only the affected plane, re-run healthcheck, and log a
  maintenance step. Never overwrite durable memory with a continuity backup or vice
  versa.
- **Orphaned sessions:** a chat that ends without a wrap-up leaves its session row open, and healthcheck flags it forever. Old folders often arrive with a pile of them. Close them all at once — each is closed at its own last step's time, so the history stays honest:
  ```bash
  python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite close_orphans
  ```
  The current session is never touched. Log a `maintenance` step afterwards.
- **SQLite journals:** SQLite owns recovery. Preserve WAL, SHM and rollback journals; do not infer freshness from row counts or move sidecars during normal operations. Use the storage and recovery procedure above. Historical quarantined backups are evidence, not an automatically selected source of truth.


## Timestamp Policy

All timestamps follow a consistent standard:
- **DB storage:** UTC with Z suffix: `2026-02-12T01:13:51Z`
- **Markdown files:** Local time with UTC offset: `2026-02-12T02:13:51+01:00`

This makes DB timestamps sortable and consistent, while markdown stays human-friendly.

## Redaction Rule

Never store passwords, API keys, tokens, bank details, personal identity numbers,
private keys, session cookies, or sensitive credentials in either database or any
projection. Redaction applies recursively to JSON values, command summaries, Git URLs,
environment excerpts, file paths, vendor summaries, and transcript-derived excerpts.
Store transcript location and offset only, never the transcript. Replace sensitive data
with `[REDACTED]` before writing; the helper also enforces structured redaction.

## Artifact Tracking

Whenever you produce a deliverable (PDF, document, presentation, code file, email draft, landing page — anything the user might want to find later), register it (omit `--id` — the script assigns `ART-NNNN`):
```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite upsert_artifact \
  --path "relative/path/to/file" --description "Brief description" --tags "topic, format"
```

Artifacts also appear in INDEX.md when rebuilt, so the user can see all deliverables at a glance.

## Schema Versioning

The durable DB is schema v6. It adds `index_projection_state`, `index_snapshot`, and
`index_item_policy` plus 21 dirty-mark triggers over the v5 continuity-promotion
schema. The separate continuity DB remains schema v1. Both store independent schema
and skill metadata. On boot, check both through `version` and `continuity_status`. If
outdated, use the consent-gated `upgrade`; do not run a write through an older helper.
The lower-level durable migration command remains:
```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite migrate
```

Migrations are **additive-only and idempotent** — they create what's missing and stamp metadata; they never drop or rewrite rows. Existing v1/v2/v3 databases upgrade in place with zero row loss. Prefer the `upgrade` command over bare `migrate` for old folders: it backs up first and rebuilds the index afterwards.

## Context Budget

From `config.yaml` — respect these limits (healthcheck reads them from config, so changing them there is enough):

- `index_target_lines`: Soft optional-inclusion cap for INDEX.md (default 100).
- `index_review_lines`: Healthcheck review threshold (default 120).
- `index_max_lines`: Normal hard ceiling (default 150). Mandatory durable pointers are
  retained even when they force overflow; the file is never padded toward 100.
- `summary_max_bullets`: Max bullets per session summary (default 12).
- `index_state_bullets`: Max state snapshot bullets in INDEX (default 3).
- `boot_load_steps`: Recent steps to load at boot (default 10).
- `changelog_max_lines`: Max lines for CHANGELOG.md before rotation (default 300).
- `continuity.current_max_lines`: `CURRENT.md` maximum (default 45).
- `continuity.current_max_chars`: `CURRENT.md` maximum (default 6000).
- `continuity.resume_capsule_max_chars`: resume capsule maximum (default 4800).
- `continuity.max_tool_calls_without_checkpoint`: semantic gap (default 5).
- `continuity.checkpoint_max_age_minutes`: recommended age target (default 15).

An explicit legacy or custom INDEX policy is preserved during normal upgrade. A lone
legacy `index_max_lines: 60` therefore resolves to 60 / 60 / 60 until the user opts in
with `upgrade --adopt-index-defaults`. Optional pointers omitted from INDEX remain in
SQLite, FTS, and embeddings and are reachable with `search`.

## ID Conventions

- session_id: `S-YYYYMMDD-HHMM`
- step_id: `STEP-0001`, `STEP-0002`, ... (auto-assigned)
- task_id: `TASK-0001`, ... (auto-assigned)
- decision_id: `DEC-0001`, ... (auto-assigned)
- artifact_id: `ART-0001`, ... (auto-assigned)

**All IDs come from the script's output.** Never invent or guess an id — omit `--id` to create, and reuse the printed id to update. `next_step`, `next_task`, `next_decision`, `next_artifact` are available if you need to know an id in advance.

## INDEX.md Format

INDEX format 2 is helper-owned and follows this section order. The generated header
binds the file to the committed projection revision, generator, snapshot source,
configuration hash, and UTC generation time:

```markdown
<!-- GENERATED: format=2 generator=6.0.4 source_revision=17 generated=2026-08-30T12:00:00Z snapshot_source=curated snapshot_as_of=STEP-0425 config_sha256=0123456789abcdef -->
# Project Index

## State Snapshot
- <bullet 1>
- <bullet 2>
- <bullet 3>

## Active Tasks
- ⚠️ TASK-NNNN [blocked] <short title> (last_step: STEP-NNNN)

## Recently Completed Tasks
- ✅ TASK-NNNN [completed] <short title> (last_step: STEP-NNNN)

## Decisions
- 🔄 DEC-NNNN [pending] <short title> (last_step: STEP-NNNN)
- ✅ DEC-NNNN [accepted] <short title> (last_step: STEP-NNNN)

## Artifacts
- ART-NNNN `path/to/file` -- description

## Latest
- last_session: S-YYYYMMDD-HHMM
- last_session_status: open
- last_step: STEP-NNNN
```

The sole curated source of State Snapshot is the durable `index_snapshot` row. Use
`set_index_snapshot --from-json FILE`, `set_index_snapshot --clear`, or
`end_session --snapshot-from-json FILE`; refresh and repair never overwrite a curated
or migrated snapshot. When no row exists, the renderer supplies a meaningful generated
fallback without storing it.

## Initialization (new project_memory)

When setting up a new project memory, the init procedure must copy `scripts/memory_db.py`,
`scripts/continuity_hook.py`, `scripts/checkpoint.sh`, and `scripts/checkpoint.ps1` from
this skill bundle into `project_memory/scripts/`. This keeps the helper and both safe
checkpoint front doors inside the selected project with predictable paths and no
dependency on where the skill itself is installed.

See `references/init_guide.md` for the full step-by-step.

## Works With Any Agent

Every procedure above is plain shell commands against a script that lives *inside the project*, at a relative path from the workspace root. Nothing depends on where the skill is installed, or on any agent-specific tool. That is deliberate: the same instructions drive Claude (Cowork, Claude Code) and OpenAI Codex.

Codex can install the supplied `.codex-plugin` folder for native hooks, or use the
standalone skill folder / AGENTS snippet as a portable fallback. Claude Code can install
the `.skill` or `.plugin`; Cowork uses portable-policy mode in the selected workspace.
Where a host lacks native hooks, the agent itself enforces the same five-tool and boot
resume policy. Never claim native compaction coverage when `version` reports
`portable-policy` or `shell-only`.

## Resources

### scripts/
- `memory_db.py` — shared CLI/importable implementation (v6.0.4; durable schema v6,
  continuity schema v1, INDEX format 2). Every package copy must be byte-identical.
- `continuity_hook.py` — fail-open Codex and Claude Code native hook adapter.
- `checkpoint.sh` / `checkpoint.ps1` — session-binding checkpoint front doors. Use
  these for manual shell checkpoints; do not bypass an ambiguity refusal.
- `setup_embeddings.sh` (macOS/Linux) / `setup_embeddings.ps1` (Windows) — optional, guided installer for local embeddings. Requires confirmation; never installs silently. Each packaged variant ships the one for its platform.

### references/
- `init_guide.md` — Step-by-step guide for creating `project_memory/` from scratch.
- `SETUP-EMBEDDINGS.md` — Manual tier-2 setup tutorial, one section per OS.
- `UPGRADE.md` — Consent-gated, backup-first upgrade to v6.
- `CONTINUITY.md` — Checkpoint, resume, promotion, recovery, and diagnostics reference.
- `HOST-COMPATIBILITY.md` — Native-hooks, portable-policy, and shell-only capability matrix.

### Not shipped inside the skill
These are installed once per machine rather than per project, so they ship alongside the skill rather than inside it:

- `mcp-server/` — the optional direct v6 memory MCP server with continuity and durable
  INDEX projection tools.
- `mcp-bridge/` — the optional MCP embed bridge that restores tier 2 in sandboxed environments, plus `REGISTER.md` for Claude Desktop/Cowork, Claude Code and Codex on all three OSes.
- `plugin/` — both of the above bundled with this skill, installable in one step. `plugin/DEPLOY.md` has the install instructions and the "which front door am I using?" decision table.
