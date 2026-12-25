# 6.1 routing note

For schema 7 use API-6.1.md in the skill references. The retained material below describes schema-6 compatibility. It does not authorize migration or certify native hooks for this candidate.

# Upgrade to Project Memory v6.0.4

**v6.0.4 — Storage and save safety.** Preserve WAL and journal files for SQLite,
take coherent online backups, refuse unsafe copy access to WAL databases, serialize
cooperating helper connections with an OS-owned lock, and keep ordinary source saves
and their FTS changes in one transaction. Failures report known or uncertain commit
state. Corrupt continuity requires explicit recovery rather than automatic replacement.
Durable schema 6, continuity schema 1, INDEX format 2 and existing vectors are preserved.
>

The same helper also retains the full additive upgrade path from v5.5 and older.
Every upgrade is consent-gated, backup-first, and idempotent.

## Required consent

For an existing v6 project older than 6.0.4, ask exactly once and wait:

> Upgrade this project's Project Memory helper to v6.0.4? It repairs SQLite journal, backup and save-failure handling, and refuses unsafe copy access to WAL databases. Direct mode must be configured consistently across clients. Durable schema stays 6; continuity schema stays 1; INDEX format 2, session-bound checkpoints, existing records and embeddings are preserved. Backups are taken first.

Options: `Yes, upgrade` / `Not now`

For a pre-v6 project, ask:

> Upgrade this project's memory system to v6.0.4? It adds compaction-safe, session-bound working checkpoints plus a failure-safe durable INDEX projection, upgrades durable schema additively to 6, and takes backups before changing anything.

If the user declines, continue at the installed version and do not ask again that
session. Do not replace the project helper or stamp versions before consent.

## Guarantees

- A v6 patch creates `memory.sqlite.pre-v6.0.4.bak` and, when continuity exists,
  `runtime/continuity.sqlite.pre-v6.0.4.bak` before changes.
- A pre-v6 durable upgrade creates `memory.sqlite.pre-v6.bak` before schema changes.
- `config.yaml.pre-v6.0.4.bak` is created only when configuration will be modified.
- Existing `.pre-vN.bak` and rolling `.bak` files remain preserved. Patch backups are
  never replaced unless `--force-backup` is explicit; existing v6.0.2 backups remain
  historical evidence and are not renamed.
- Durable schema becomes v6 with the three INDEX tables and all 21 dirty-mark triggers;
  continuity schema stays v1.
- Existing sessions, steps, tasks, decisions, artifacts, file hashes, FTS rows,
  promotion rows, continuity rows, and unknown metadata are preserved.
- Existing embedding identity tuples, dimensions, model names, and vector BLOB bytes
  remain unchanged. The patch never runs `reindex_embeddings` automatically.
- FTS is rebuilt only when it is out of sync.
- Exactly one durable maintenance step records a successful upgrade. A second completed
  v6.0.4 run performs read-only verification and adds no backup, config rewrite,
  snapshot migration, projection rewrite, or step.
- A meaningful existing State Snapshot is migrated before the first v2 refresh.
  Generated fallback is used when no durable snapshot exists.
- `INDEX.md` is regenerated atomically from SQLite. Users must not edit it,
  `CURRENT.md`, `current.json`, or resume markers manually.

## INDEX policy migration

- If none of the three INDEX keys exists, normal upgrade inserts
  `index_target_lines: 100`, `index_review_lines: 120`, and
  `index_max_lines: 150` atomically.
- If any INDEX key exists, normal upgrade preserves all explicit values and derives
  missing effective values safely. A lone legacy `index_max_lines: 60` therefore
  remains effective 60 / 60 / 60.
- Only explicit opt-in with `upgrade --adopt-index-defaults` overwrites INDEX values
  with 100 / 120 / 150.
- Optional pointers may be omitted to meet policy, but no durable row, FTS row, or
  embedding is deleted.

## Agent-driven upgrade

After consent, stop all older helpers and clients before copying the new scripts.
Use the consistent storage-mode procedure below; a WAL database requires direct access.


1. Copy this bundle's `scripts/memory_db.py`, `scripts/continuity_hook.py`,
   `scripts/checkpoint.sh`, and `scripts/checkpoint.ps1` into the project's
   `project_memory/scripts/` directory. Preserve executable permission on
   `checkpoint.sh`.
2. Run from the project root:

   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite upgrade
   ```

   Windows uses `python` instead of `python3`.

3. Inspect durable and continuity row counts plus the before/after embedding identity
   hash. They must agree apart from the single maintenance step.
4. Run:

   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite version
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite continuity_status
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite healthcheck
   ```

Expected values are helper `6.0.4`, durable schema `6`, continuity schema `1`, INDEX
format `2`, and `index_trusted: true`. Do not run `reindex_embeddings` merely for this
upgrade. Existing tier-2 search continues with
the existing vectors; the new maintenance row can be embedded later through the normal
save-time or explicit missing-vector workflow.

## What changes

| Area | v6.0.4 behavior |
|---|---|
| Durable DB | Schema v6, three INDEX tables, 21 dirty triggers, one maintenance step |
| Continuity DB | Version stamp only; schema v1 and provisional semantics unchanged |
| INDEX | Format 2, revisioned atomic generation, automatic repair and trust reporting |
| Snapshot/policy | Durable curated snapshot plus item visibility and grouping controls |
| Limits | 100 target / 120 review / 150 maximum, with explicit legacy values preserved |
| Checkpoints | Bundled shell/PowerShell front doors, strict native identity resolution, explicit portable fallback, and clone-based rebind recovery |
| Hooks | Existing fail-open lifecycle behavior plus quiet stale-only SessionStart INDEX repair |
| Retrieval | FTS ranking, embeddings, BLOB format, model, and RRF remain unchanged |

## Restore

Stop every writer before restoring. To restore the prior v6 helper, restore the matching
`memory.sqlite.pre-v6.0.4.bak`,
`runtime/continuity.sqlite.pre-v6.0.4.bak` when present, and
`config.yaml.pre-v6.0.4.bak` when created, together with the old helper and checkpoint
front doors. Existing `.pre-v6.0.2.bak` files remain valid historical backups and must
not be overwritten. For a pre-v6
rollback, restore `memory.sqlite.pre-v6.bak` with the matching older helper. Do not
downgrade only the helper, and never replace one database plane with the other plane's
backup.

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
continuity stage separately. Success and failure responses identify commit state;
maintenance and cross-plane operations are not claimed to be one global transaction.
SQLite `synchronous=NORMAL` is unchanged: this is not a power-loss durability guarantee.


## Corrective revision 2

MCP upgrade status observes existing durable and continuity databases in the selected
I/O mode without bootstrapping or changing journaling. Postflight diagnostic failure
adds `POSTFLIGHT_FAILED` while preserving the upgrade result. Do not repeat a
committed upgrade to fix its diagnostics.

Checkpoint idempotency-key reuse by another host session or agent is rejected as
`OWNER_MISMATCH`, including identical payloads. Rejected reuse leaves owner and
checkpoint state unchanged; same-owner retries still deduplicate.

Ordinary save commands commit source plus FTS before optional embedding provider
work. File-content observations occur before database ownership. A later vector
publication rechecks the source row and embedding configuration under a fresh guard;
changed input yields `obsolete`. The response exposes `follow_up.embedding` separately
from source commit status. `failed` or `unknown` follow-up never authorizes retrying
a committed source save. `durable_queue: false` means there is no persistent job:
provider work is synchronous before response, and interruption may require a separate
embedding repair. Promotion and explicit embedding maintenance retain their legacy
execution paths. Durable jobs and globally versioned vectors are deferred to 6.1.
