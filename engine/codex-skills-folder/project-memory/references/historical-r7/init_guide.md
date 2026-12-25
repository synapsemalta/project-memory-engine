# 6.1 routing note

For schema 7 use API-6.1.md in the skill references. The retained material below describes schema-6 compatibility. It does not authorize migration or certify native hooks for this candidate.

# Initialization Guide — Project Memory v6.0.4

Use this only after the user agrees to persistent memory setup for a genuinely
multi-session project. If the workspace is inside active Dropbox, OneDrive, or Google
Drive sync, warn that synced SQLite can create conflicted copies and suggest a local
project folder or paused sync.

## 1. Create the project structure

```text
project_memory/
  scripts/
  SUMMARIES/
  ARCHIVE/
```

The helper creates `runtime/`, `runtime/sessions/`, `runtime/agents/`, and
`runtime/pending/` privately during the v6 initialization.

Copy all four bundled continuity scripts:

- `scripts/memory_db.py` → `project_memory/scripts/memory_db.py`
- `scripts/continuity_hook.py` → `project_memory/scripts/continuity_hook.py`
- `scripts/checkpoint.sh` → `project_memory/scripts/checkpoint.sh`
- `scripts/checkpoint.ps1` → `project_memory/scripts/checkpoint.ps1`

Preserve executable permission on `checkpoint.sh`. All future manual checkpoints use
the project-local front door; other shell commands use the predictable helper path.

## 2. Create configuration

Ask for project name, goal, stack, and important constraints. Use:

```yaml
project_name: "<ask user>"
goal: "<ask user>"
stack: "<ask user>"
important_constraints:
  - "DB is durable truth; continuity is provisional; workspace wins"
context_budget:
  index_target_lines: 100
  index_review_lines: 120
  index_max_lines: 150
  summary_max_bullets: 12
  index_state_bullets: 3
  boot_load_steps: 10
  changelog_max_lines: 300
embeddings:
  mode: auto
  model: "qwen3-embedding:0.6b"
  endpoint: "http://localhost:11434"
  vector_min_cos: 0.45
continuity:
  enabled: true
  max_tool_calls_without_checkpoint: 5
  checkpoint_max_age_minutes: 15
  current_max_lines: 45
  current_max_chars: 6000
  resume_capsule_max_chars: 4800
  checkpoint_retention_per_agent: 5
  emergency_snapshot_retention_per_session: 10
  store_vendor_compact_summary: hash
  fail_mode: open
  block_manual_compact_without_checkpoint: false
  context_reserve_percent: 0.20
  context_reserve_min_tokens: 32000
  context_reserve_max_tokens: 64000
```

Unknown or invalid continuity values fall back safely per key. `enabled: false` keeps
durable saving and retrieval without continuity writes.

## 3. Create boot and pointer files

`BOOT.md` must place this contract near the top:

1. **Chat is disposable.** Durable history lives in `memory.sqlite`; unfinished intent lives in the continuity store.
2. **Recover before work.** When `resume_required` is set, run `resume` before reading broadly, editing, or calling project tools.
3. **Checkpoint the gap.** Never exceed five tool calls without a durable save or semantic checkpoint.
4. **Save before pressure.** Checkpoint before large outputs, broad searches, subagents, model changes, and risky operations.
5. **Do not promote guesses.** Hypotheses and compact summaries are provisional until explicitly validated and promoted.
6. **Workspace wins.** Reconcile the checkpoint against the current files and Git state before continuing.

Then include the normal durable boot, autosave, tag, search, rebuild, and wrap rules from
`SKILL.md`.

Create empty `TASKS.md` and `DECISIONS.md` plus a `CHANGELOG.md` heading. Do not
hand-create `INDEX.md` or `CURRENT.md`; the helper generates both from their
authoritative SQLite planes.

## 4. Initialize both databases

The user's setup consent authorizes this fresh initialization. Run:

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite upgrade
```

Windows uses `python`. The command embeds the durable schema when `schema.sql` is absent,
creates durable schema v6 with the three INDEX tables and 21 dirty triggers, creates
separate continuity schema v1, adds missing config and boot defaults without overwriting
values, generates a clean INDEX v2 plus `CURRENT.md`, and runs healthcheck.

For human-readable schema documentation, an optional `schema.sql` may contain the
durable tables from the helper's embedded schema, including the continuity-promotion
ledger and v6 INDEX tables. The embedded migration remains authoritative. For example,
the v5 ledger is:

```sql
CREATE TABLE IF NOT EXISTS checkpoint_promotions (
  checkpoint_id TEXT NOT NULL,
  item_key TEXT NOT NULL,
  kind TEXT NOT NULL,
  ref_id TEXT NOT NULL,
  promoted_ts TEXT NOT NULL,
  PRIMARY KEY (checkpoint_id, item_key),
  UNIQUE (kind, ref_id)
);
```

The FTS5 virtual table remains conditional and is created by the helper only when the
runtime supports it.

## 5. Seed meaningful durable state

The upgrade logs its own maintenance record. At the user's first meaningful project
action, open the normal durable session if needed and record a setup or implementation
step with 3-6 tags:

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite new_session
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite add_step \
  --type setup --summary "Initialized Project Memory v6.0.4" \
  --tags "setup,memory,continuity,project-memory"
```

Do not create a durable session merely because boot ran.

## 6. Verify

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite version
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite continuity_status
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite healthcheck
```

Expect helper 6.0.4, durable schema 6, continuity schema 1, INDEX format 2 and
`index_trusted: true`, all 21 dirty triggers, both SQLite integrity checks, effective
100 / 120 / 150 policy, a meaningful generated fallback snapshot, a bounded
`CURRENT.md`, private runtime permissions on macOS/Linux, and no pending emergency
files.

## 7. Optional semantic retrieval

Continuity never depends on embeddings. If durable capabilities report tier 1, offer
the local tier-2 setup once using the exact wording in `SKILL.md`. If declined, set
`meta.embed_setup_declined=1`. See `SETUP-EMBEDDINGS.md` for platform instructions.
