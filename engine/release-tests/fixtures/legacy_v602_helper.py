#!/usr/bin/env python3
"""
Project Memory DB Helper v6 — durable memory plus Continuity Guard.

Usage:
  python3 memory_db.py <db_path> <command> [options]

Commands:
  boot              — Validate INDEX pointers, load latest session + recent steps + active
                      tasks; report stale open sessions, file drift, retrieval capabilities
  version           — Print script + DB versions (used by the boot self-upgrade check)
  new_session       — Create a new session row, print session_id
  end_session       — Close current session (--summary-path)
  next_step         — Print the next available STEP-NNNN id
  next_task         — Print the next available TASK-NNNN id
  next_decision     — Print the next available DEC-NNNN id
  next_artifact     — Print the next available ART-NNNN id
  add_step          — Insert a step (--type, --summary, --details, --files, --task,
                      --decision, --tags)
  upsert_task       — Create (omit --id) or update (--id) a task (--status, --summary, --tags)
  upsert_decision   — Create or update a decision (--status, --summary, --rationale, --tags)
  upsert_artifact   — Create or update an artifact (--path, --description, --tags)
  search            — Hybrid ranked search (query, --in, --limit, --tier, --query-vector)
  check_files       — Report tracked files changed or deleted since their last logged hash
  close_orphans     — Close every open session except the latest, at its last step's time
  rebuild_index     — Query DB state for INDEX.md rebuild, print as markdown
  status            — Print current DB status summary
  healthcheck       — Verify DB integrity, INDEX consistency, budgets (read from config.yaml)
  migrate           — Create/upgrade schema and stamp version metadata (additive-only)
  upgrade           — One-shot folder upgrade: .pre-vN.bak -> migrate -> reindex_fts -> report
  reindex_fts       — Rebuild the FTS5 index from the base tables
  probe_embeddings  — Check the local embedding endpoint; cache the result
  reindex_embeddings— Backfill embedding vectors for rows that lack one
  pending_vectors   — Print JSON of rows that still need a vector (ferry step 1)
  store_vectors     — Store vectors ferried in as JSON (ferry step 3, --from-json)
  set_meta          — Set a meta key (used to remember one-time user declines)
  checkpoint        — Save provisional semantic working state in continuity.sqlite
  resume            — Reconcile and emit a bounded continuity capsule
  compaction_event  — Record pre/post/recovered compaction lifecycle state
  promote_checkpoint— Promote explicitly classified checkpoint items durably
  continuity_status — Report checkpoint, marker, generation, counter and drift state
  continuity_tick   — Host-adapter counter update after a tool call

v4.5 adds the MCP ferry path (for sandboxed agents that cannot reach the host's
embedding endpoint): `pending_vectors` -> the agent embeds via an MCP bridge tool ->
`store_vectors --from-json` / `search --query-vector`. No new schema.

v4 upgrades over v3:
  - Hybrid retrieval: FTS5 (BM25) + save-time tags + optional local embedding vectors,
    merged with Reciprocal Rank Fusion. Silent, automatic tier degradation.
  - Schema v4: `tags` columns, `embeddings` table, `mem_fts` FTS5 virtual table.
  - Local embeddings via an Ollama-compatible HTTP endpoint (stdlib urllib only).
  - Boot-time self-upgrade support + downgrade guard (never write with an older script).
  - Checkpointed reindex commands (interrupt-safe, resumable).

Design contract (do not break): every command is a `cmd_*` function taking (conn, args).
`main()` is a thin argparse layer. The MCP server imports this module directly.

v6 adds a separate provisional continuity plane. Checkpoints never enter FTS or the
embedding table unless explicitly promoted into ordinary durable rows.
"""

import argparse
import contextlib
import hashlib
import io
import json
import math
import os
import re
import secrets
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone


SCHEMA_VERSION = '6'
SKILL_VERSION = '6.0.2'
CONTINUITY_SCHEMA_VERSION = '1'
INDEX_FORMAT_VERSION = 2
INDEX_TARGET_LINES_DEFAULT = 100
INDEX_REVIEW_LINES_DEFAULT = 120
INDEX_MAX_LINES_DEFAULT = 150
INDEX_CHARS_PER_LINE = 160
INDEX_ENTRY_MAX_CHARS = 240
INDEX_OPTIONAL_COMPLETED_TASKS = 5
INDEX_OPTIONAL_SETTLED_DECISIONS = 10
INDEX_OPTIONAL_ARTIFACTS = 10
INDEX_STATE_BULLETS_DEFAULT = 3
INDEX_STATE_BULLETS_MIN = 1
INDEX_STATE_BULLETS_MAX = 5
INDEX_POLICY_GROUP_MAX_CHARS = 60
INDEX_SNAPSHOT_MAX_BULLETS = 20
INDEX_SNAPSHOT_BULLET_MAX_CHARS = 500
INDEX_CANDIDATE_MIN_POOL = 200
LOCK_STALE_SECONDS = 600  # 10 minutes
HOOK_HEARTBEAT_FRESH_SECONDS = 24 * 60 * 60

# Embedding defaults (all overridable via config.yaml -> embeddings:)
DEFAULT_EMBED_ENDPOINT = 'http://localhost:11434'
DEFAULT_EMBED_MODEL = 'qwen3-embedding:0.6b'
DEFAULT_EMBED_MODE = 'auto'          # auto | off | required
DEFAULT_VECTOR_MIN_COS = 0.45
PROBE_TIMEOUT = 3
EMBED_TIMEOUT = 30
PROBE_CACHE_SECONDS = 900            # 15 minutes
RRF_K = 60                           # Reciprocal Rank Fusion constant

FTS_KINDS = ('steps', 'tasks', 'decisions', 'artifacts')

CONTINUITY_DEFAULTS = {
    'enabled': True,
    'max_tool_calls_without_checkpoint': 5,
    'checkpoint_max_age_minutes': 15,
    'current_max_lines': 45,
    'current_max_chars': 6000,
    'resume_capsule_max_chars': 4800,
    'checkpoint_retention_per_agent': 5,
    'emergency_snapshot_retention_per_session': 10,
    'store_vendor_compact_summary': 'hash',
    'fail_mode': 'open',
    'block_manual_compact_without_checkpoint': False,
    'context_reserve_percent': 0.20,
    'context_reserve_min_tokens': 32000,
    'context_reserve_max_tokens': 64000,
}

PROMOTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS checkpoint_promotions (
  checkpoint_id TEXT NOT NULL,
  item_key TEXT NOT NULL,
  kind TEXT NOT NULL,
  ref_id TEXT NOT NULL,
  promoted_ts TEXT NOT NULL,
  PRIMARY KEY (checkpoint_id, item_key),
  UNIQUE (kind, ref_id)
);
"""

CONTINUITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS continuity_meta (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS host_sessions (
  host_session_key TEXT PRIMARY KEY,
  host TEXT NOT NULL,
  host_session_id TEXT,
  project_session_id TEXT,
  model TEXT,
  created_ts TEXT NOT NULL,
  updated_ts TEXT NOT NULL,
  compaction_generation INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS agent_state (
  host_session_key TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  agent_type TEXT,
  last_checkpoint_id TEXT,
  last_durable_step_id TEXT,
  tool_calls_since_checkpoint INTEGER NOT NULL DEFAULT 0,
  checkpoint_due INTEGER NOT NULL DEFAULT 0,
  resume_required INTEGER NOT NULL DEFAULT 0,
  compaction_generation INTEGER NOT NULL DEFAULT 0,
  resume_read_generation INTEGER,
  recovered_generation INTEGER,
  updated_ts TEXT NOT NULL,
  PRIMARY KEY (host_session_key, agent_id)
);

CREATE TABLE IF NOT EXISTS checkpoints (
  checkpoint_id TEXT PRIMARY KEY,
  host_session_key TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  parent_checkpoint_id TEXT,
  generation INTEGER NOT NULL,
  trigger TEXT NOT NULL,
  status TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  payload_sha256 TEXT NOT NULL,
  last_durable_step_id TEXT,
  created_ts TEXT NOT NULL,
  updated_ts TEXT NOT NULL,
  idempotency_key TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS emergency_snapshots (
  snapshot_id TEXT PRIMARY KEY,
  host_session_key TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  checkpoint_id TEXT,
  phase TEXT NOT NULL,
  trigger TEXT,
  payload_json TEXT NOT NULL,
  payload_sha256 TEXT NOT NULL,
  created_ts TEXT NOT NULL,
  idempotency_key TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS compaction_events (
  compaction_event_id TEXT PRIMARY KEY,
  host_session_key TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  generation INTEGER NOT NULL,
  phase TEXT NOT NULL,
  trigger TEXT,
  checkpoint_id TEXT,
  snapshot_id TEXT,
  vendor_summary_sha256 TEXT,
  vendor_summary_redacted TEXT,
  created_ts TEXT NOT NULL,
  idempotency_key TEXT UNIQUE
);

CREATE INDEX IF NOT EXISTS idx_cp_agent ON checkpoints(host_session_key, agent_id, created_ts);
CREATE INDEX IF NOT EXISTS idx_snap_session ON emergency_snapshots(host_session_key, agent_id, created_ts);
CREATE INDEX IF NOT EXISTS idx_comp_session ON compaction_events(host_session_key, agent_id, generation);
"""

DEFAULT_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY,
  start_ts TEXT NOT NULL,
  end_ts TEXT,
  summary_path TEXT
);

CREATE TABLE IF NOT EXISTS steps (
  step_id TEXT PRIMARY KEY,
  ts TEXT NOT NULL,
  session_id TEXT NOT NULL,
  type TEXT NOT NULL,
  summary TEXT NOT NULL,
  details TEXT,
  files_changed TEXT,
  related_task_id TEXT,
  related_decision_id TEXT,
  tags TEXT,
  FOREIGN KEY(session_id) REFERENCES sessions(session_id)
);

CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  summary TEXT NOT NULL,
  last_step_id TEXT,
  updated_ts TEXT,
  tags TEXT
);

CREATE TABLE IF NOT EXISTS decisions (
  decision_id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  summary TEXT NOT NULL,
  rationale TEXT,
  last_step_id TEXT,
  updated_ts TEXT,
  tags TEXT
);

CREATE TABLE IF NOT EXISTS artifacts (
  artifact_id TEXT PRIMARY KEY,
  path TEXT NOT NULL,
  description TEXT,
  last_step_id TEXT,
  updated_ts TEXT,
  tags TEXT
);

CREATE TABLE IF NOT EXISTS files (
  path TEXT PRIMARY KEY,
  last_hash TEXT,
  last_seen_ts TEXT
);

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS embeddings (
  kind TEXT NOT NULL,
  ref_id TEXT NOT NULL,
  model TEXT NOT NULL,
  dim INTEGER NOT NULL,
  vec BLOB NOT NULL,
  updated_ts TEXT,
  PRIMARY KEY (kind, ref_id, model)
);

CREATE INDEX IF NOT EXISTS idx_steps_ts ON steps(ts);
CREATE INDEX IF NOT EXISTS idx_steps_session ON steps(session_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_decisions_status ON decisions(status);
CREATE INDEX IF NOT EXISTS idx_embeddings_model ON embeddings(model);
"""

# Installed only by migrate/upgrade/new-project initialization.  Ordinary reads call
# DEFAULT_SCHEMA through _bootstrap_tables and must never partially install schema 6.
INDEX_SCHEMA_V6 = """
CREATE TABLE IF NOT EXISTS index_snapshot (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  bullets_json TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('curated', 'migrated')),
  as_of_step_id TEXT,
  updated_ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS index_item_policy (
  kind TEXT NOT NULL CHECK (kind IN ('task', 'decision', 'artifact')),
  ref_id TEXT NOT NULL,
  visibility TEXT NOT NULL DEFAULT 'auto'
    CHECK (visibility IN ('auto', 'pinned', 'hidden')),
  group_name TEXT,
  updated_ts TEXT NOT NULL,
  PRIMARY KEY (kind, ref_id)
);

CREATE TABLE IF NOT EXISTS index_projection_state (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  source_revision INTEGER NOT NULL DEFAULT 0,
  projected_revision INTEGER NOT NULL DEFAULT -1,
  format_version INTEGER NOT NULL DEFAULT 0,
  generator_version TEXT,
  config_sha256 TEXT,
  content_sha256 TEXT,
  generated_ts TEXT,
  last_attempt_ts TEXT,
  dirty_ts TEXT,
  dirty_reason TEXT,
  last_error TEXT,
  line_count INTEGER,
  char_count INTEGER,
  byte_count INTEGER,
  token_estimate INTEGER,
  longest_line_chars INTEGER,
  mandatory_entries INTEGER,
  optional_entries INTEGER,
  omitted_optional_entries INTEGER,
  group_count INTEGER,
  overflow_mode TEXT NOT NULL DEFAULT 'none'
    CHECK (overflow_mode IN (
      'none',
      'mandatory_above_target',
      'mandatory_above_max'
    ))
);

INSERT INTO index_projection_state (singleton)
VALUES (1)
ON CONFLICT(singleton) DO NOTHING;
"""

INDEX_SOURCE_TABLES = (
    'sessions', 'steps', 'tasks', 'decisions', 'artifacts',
    'index_snapshot', 'index_item_policy',
)

TASK_ATTENTION_0 = {'blocked', 'at_risk'}
TASK_ATTENTION_1 = {'waiting', 'on_hold', 'deferred'}
TASK_UNDERWAY = {'in_progress', 'active', 'doing', 'started', 'underway'}
TASK_QUEUED = {
    'pending', 'todo', 'to_do', 'backlog', 'planned', 'open', 'not_started',
}
TASK_TERMINAL = {
    'completed', 'complete', 'done', 'closed', 'cancelled', 'canceled',
    'archived', 'superseded', 'abandoned',
}
DECISION_UNRESOLVED = {'proposed', 'pending', 'open', 'under_review', 'draft'}
DECISION_SETTLED = {
    'accepted', 'approved', 'adopted', 'decided', 'final', 'active', 'current',
    'enforced', 'implemented',
}
DECISION_RETIRED = {
    'rejected', 'declined', 'superseded', 'reversed', 'archived', 'deprecated',
    'cancelled', 'canceled',
}

FTS_SCHEMA = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS mem_fts USING fts5("
    "kind UNINDEXED, ref_id UNINDEXED, summary, details, tags, extra, "
    "tokenize = 'porter unicode61')"
)


# ── Timestamp helpers ──────────────────────────────────────────────────────

def utc_now():
    """UTC timestamp for DB storage."""
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def local_now():
    """Local timestamp with UTC offset for markdown."""
    now = datetime.now().astimezone()
    return now.strftime('%Y-%m-%dT%H:%M:%S') + _format_offset(now)


def _format_offset(dt):
    """Format timezone offset as +HH:MM."""
    offset = dt.utcoffset()
    if offset is None:
        return 'Z'
    total_seconds = int(offset.total_seconds())
    sign = '+' if total_seconds >= 0 else '-'
    total_seconds = abs(total_seconds)
    hours, remainder = divmod(total_seconds, 3600)
    minutes = remainder // 60
    return f'{sign}{hours:02d}:{minutes:02d}'


def _parse_utc(ts):
    """Parse a DB UTC timestamp; returns aware datetime or None."""
    try:
        return datetime.strptime(ts, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _age_hours(ts):
    """Hours elapsed since a DB UTC timestamp, or None."""
    dt = _parse_utc(ts)
    if not dt:
        return None
    return (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0


def _fmt_age(hours):
    if hours is None:
        return '?'
    if hours < 1:
        return f"{int(hours * 60)}m ago"
    if hours < 48:
        return f"{hours:.1f}h ago"
    return f"{hours / 24:.1f}d ago"


# ── Config (lightweight YAML value reader, no dependencies) ────────────────

def read_config_int(db_dir, key, default):
    """Read an integer value like `key: 60` from config.yaml next to the DB."""
    path = os.path.join(db_dir, 'config.yaml')
    try:
        with open(path) as f:
            m = re.search(rf'^\s*{re.escape(key)}:\s*(\d+)', f.read(), re.MULTILINE)
            if m:
                return int(m.group(1))
    except OSError:
        pass
    return default


def read_config_block(db_dir, block):
    """Read a nested mapping like `embeddings:` into a plain dict of strings.

    Dependency-free: captures the indented lines that follow `<block>:` and pulls
    `key: value` pairs out of them, stripping quotes and trailing comments.
    """
    path = os.path.join(db_dir, 'config.yaml')
    out = {}
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return out

    lines = text.splitlines()
    inside = False
    base_indent = 0
    for line in lines:
        if not inside:
            m = re.match(rf'^(\s*){re.escape(block)}:\s*$', line)
            if m:
                inside = True
                base_indent = len(m.group(1))
            continue
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= base_indent:
            break
        m = re.match(r'^\s*([A-Za-z0-9_]+):\s*(.*?)\s*$', line)
        if not m:
            continue
        key, raw = m.group(1), m.group(2)
        raw = re.sub(r'\s+#.*$', '', raw).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
            raw = raw[1:-1]
        out[key] = raw
    return out


def _positive_config_int(raw):
    value = str(raw).strip() if raw is not None else ''
    if not re.fullmatch(r'[1-9][0-9]*', value):
        return None
    return int(value)


def index_config(db_dir, warn=False):
    """Resolve the scoped INDEX projection policy and its canonical hash."""
    raw = read_config_block(db_dir, 'context_budget')
    warnings = []
    present = {
        key: key in raw
        for key in ('index_target_lines', 'index_review_lines', 'index_max_lines')
    }

    parsed = {}
    for key in (*present, 'index_state_bullets'):
        if key not in raw:
            parsed[key] = None
            continue
        parsed[key] = _positive_config_int(raw[key])
        if parsed[key] is None:
            warnings.append(f'context_budget.{key}={raw[key]!r} is invalid')

    max_lines = parsed['index_max_lines'] or INDEX_MAX_LINES_DEFAULT
    review_lines = parsed['index_review_lines'] or min(
        INDEX_REVIEW_LINES_DEFAULT, max_lines
    )
    target_lines = parsed['index_target_lines'] or min(
        INDEX_TARGET_LINES_DEFAULT, review_lines
    )
    if review_lines > max_lines:
        warnings.append('index_review_lines exceeds index_max_lines; clamped at runtime')
        review_lines = max_lines
    if target_lines > review_lines:
        warnings.append('index_target_lines exceeds index_review_lines; clamped at runtime')
        target_lines = review_lines

    state_bullets = parsed.get('index_state_bullets')
    if state_bullets is None:
        state_bullets = INDEX_STATE_BULLETS_DEFAULT
    elif not INDEX_STATE_BULLETS_MIN <= state_bullets <= INDEX_STATE_BULLETS_MAX:
        warnings.append(
            f'index_state_bullets must be {INDEX_STATE_BULLETS_MIN} through '
            f'{INDEX_STATE_BULLETS_MAX}; using {INDEX_STATE_BULLETS_DEFAULT}'
        )
        state_bullets = INDEX_STATE_BULLETS_DEFAULT

    payload = {
        'format_version': INDEX_FORMAT_VERSION,
        'target_lines': target_lines,
        'review_lines': review_lines,
        'max_lines': max_lines,
        'chars_per_line': INDEX_CHARS_PER_LINE,
        'entry_max_chars': INDEX_ENTRY_MAX_CHARS,
        'state_bullets': state_bullets,
        'optional_completed_tasks': INDEX_OPTIONAL_COMPLETED_TASKS,
        'optional_settled_decisions': INDEX_OPTIONAL_SETTLED_DECISIONS,
        'optional_artifacts': INDEX_OPTIONAL_ARTIFACTS,
        'group_max_chars': INDEX_POLICY_GROUP_MAX_CHARS,
    }
    result = dict(payload)
    result.update({
        'target_chars': target_lines * INDEX_CHARS_PER_LINE,
        'review_chars': review_lines * INDEX_CHARS_PER_LINE,
        'max_chars': max_lines * INDEX_CHARS_PER_LINE,
        'config_sha256': hashlib.sha256(canonical_json(payload).encode('utf-8')).hexdigest(),
        'warnings': warnings,
        'raw': raw,
        'present': present,
        'legacy_explicit_60': (
            present['index_max_lines'] and not present['index_target_lines'] and
            not present['index_review_lines'] and parsed['index_max_lines'] == 60
        ),
        'partial_policy': any(present.values()) and not all(present.values()),
    })
    if warn:
        for item in warnings:
            print(f'[index config] WARNING: {item}.', file=sys.stderr)
    return result


def ensure_index_config_policy(db_dir, adopt=False, backup=False, force_backup=False):
    """Insert defaults only when absent, or replace all three on explicit opt-in."""
    path = os.path.join(db_dir, 'config.yaml')
    try:
        with open(path, encoding='utf-8') as handle:
            text = handle.read()
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        text = ('project_name: "Project Memory"\n'
                'goal: "Preserve durable history and unfinished working state."\n'
                'stack: "Python, SQLite, markdown"\n')
        mode = 0o600

    raw = read_config_block(db_dir, 'context_budget') if os.path.exists(path) else {}
    keys = ('index_target_lines', 'index_review_lines', 'index_max_lines')
    old = {key: raw.get(key) for key in keys}
    if not adopt and any(key in raw for key in keys):
        return {'changed': False, 'old': old, 'new': old, 'backup': None}

    values = {
        'index_target_lines': INDEX_TARGET_LINES_DEFAULT,
        'index_review_lines': INDEX_REVIEW_LINES_DEFAULT,
        'index_max_lines': INDEX_MAX_LINES_DEFAULT,
    }
    lines = text.splitlines()
    block_start = None
    base_indent = 0
    for pos, line in enumerate(lines):
        match = re.match(r'^(\s*)context_budget:\s*(?:#.*)?$', line)
        if match:
            block_start = pos
            base_indent = len(match.group(1))
            break
    if block_start is None:
        if lines and lines[-1].strip():
            lines.append('')
        lines.append('context_budget:')
        block_start = len(lines) - 1
        block_end = len(lines)
    else:
        block_end = block_start + 1
        while block_end < len(lines):
            line = lines[block_end]
            if line.strip() and len(line) - len(line.lstrip()) <= base_indent:
                break
            block_end += 1

    indent = ' ' * (base_indent + 2)
    found = set()
    for pos in range(block_start + 1, block_end):
        match = re.match(
            r'^(\s*)(index_(?:target|review|max)_lines)(\s*:\s*)'
            r'([^#]*?)(\s*(?:#.*)?)$', lines[pos]
        )
        if not match:
            continue
        key = match.group(2)
        if key not in values:
            continue
        lines[pos] = (
            f'{match.group(1)}{key}{match.group(3)}{values[key]}{match.group(5)}'
        )
        found.add(key)
    additions = [f'{indent}{key}: {values[key]}' for key in keys if key not in found]
    lines[block_end:block_end] = additions
    updated = '\n'.join(lines) + '\n'
    if updated == text:
        return {'changed': False, 'old': old, 'new': values, 'backup': None}

    backup_path = None
    if backup and os.path.exists(path):
        backup_path = path + '.pre-v6.0.2.bak'
        if force_backup or not os.path.exists(backup_path):
            shutil.copy2(path, backup_path)
    atomic_write_text(path, updated, mode=mode)
    return {'changed': True, 'old': old, 'new': values, 'backup': backup_path}


def embed_config(db_dir):
    """Resolve the effective embedding settings (env > config.yaml > defaults)."""
    block = read_config_block(db_dir, 'embeddings')
    mode = (block.get('mode') or DEFAULT_EMBED_MODE).strip().lower()
    if mode not in ('auto', 'off', 'required'):
        mode = DEFAULT_EMBED_MODE
    model = block.get('model') or DEFAULT_EMBED_MODEL
    endpoint = block.get('endpoint') or DEFAULT_EMBED_ENDPOINT
    env_endpoint = os.environ.get('MEMORY_EMBED_ENDPOINT')
    if env_endpoint:
        endpoint = env_endpoint  # env wins
    try:
        min_cos = float(block.get('vector_min_cos', DEFAULT_VECTOR_MIN_COS))
    except (TypeError, ValueError):
        min_cos = DEFAULT_VECTOR_MIN_COS
    return {
        'mode': mode,
        'model': model.strip(),
        'endpoint': endpoint.rstrip('/'),
        'vector_min_cos': min_cos,
    }


def _parse_bool(value, default):
    if isinstance(value, bool):
        return value
    raw = str(value).strip().lower()
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    return default


def continuity_config(db_dir, warn=False):
    """Dependency-free continuity configuration with safe per-key fallback."""
    raw = read_config_block(db_dir, 'continuity')
    out = dict(CONTINUITY_DEFAULTS)
    warnings = []

    for key in ('enabled', 'block_manual_compact_without_checkpoint'):
        if key in raw:
            parsed = _parse_bool(raw[key], None)
            if parsed is None:
                warnings.append(f'continuity.{key}={raw[key]!r} is invalid')
            else:
                out[key] = parsed

    for key in (
        'max_tool_calls_without_checkpoint', 'checkpoint_max_age_minutes',
        'current_max_lines', 'current_max_chars', 'resume_capsule_max_chars',
        'checkpoint_retention_per_agent', 'emergency_snapshot_retention_per_session',
        'context_reserve_min_tokens', 'context_reserve_max_tokens',
    ):
        if key not in raw:
            continue
        try:
            value = int(raw[key])
            if value <= 0:
                raise ValueError
            out[key] = value
        except (TypeError, ValueError):
            warnings.append(f'continuity.{key}={raw[key]!r} is invalid')

    if 'context_reserve_percent' in raw:
        try:
            value = float(raw['context_reserve_percent'])
            if not 0 < value < 1:
                raise ValueError
            out['context_reserve_percent'] = value
        except (TypeError, ValueError):
            warnings.append(
                f"continuity.context_reserve_percent={raw['context_reserve_percent']!r} "
                "is invalid"
            )

    for key, allowed in (
        ('store_vendor_compact_summary', {'none', 'hash', 'redacted'}),
        ('fail_mode', {'open'}),
    ):
        if key in raw:
            value = str(raw[key]).strip().lower()
            if value in allowed:
                out[key] = value
            else:
                warnings.append(f'continuity.{key}={raw[key]!r} is invalid')

    if out['context_reserve_min_tokens'] > out['context_reserve_max_tokens']:
        warnings.append('continuity reserve min exceeds max')
        out['context_reserve_min_tokens'] = CONTINUITY_DEFAULTS['context_reserve_min_tokens']
        out['context_reserve_max_tokens'] = CONTINUITY_DEFAULTS['context_reserve_max_tokens']

    # Smaller projection budgets cannot carry the mandatory recovery headings. Treat
    # them as invalid instead of obeying a value that would silently drop authority,
    # constraints, or durable pointers.
    for key, minimum in (
        ('current_max_lines', 25),
        ('current_max_chars', 900),
        ('resume_capsule_max_chars', 600),
    ):
        if out[key] < minimum:
            warnings.append(f'continuity.{key}={out[key]!r} is below safe minimum {minimum}')
            out[key] = CONTINUITY_DEFAULTS[key]

    if warn:
        for item in warnings:
            print(f'[continuity config] WARNING: {item}; using the default.',
                  file=sys.stderr)
    out['_warnings'] = warnings
    return out


def _yaml_value(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, str):
        return json.dumps(value)
    return str(value)


def _replace_with_retry(source, destination):
    """Atomic replacement with the normative Windows sharing-error retry schedule."""
    delays = (0.025, 0.050, 0.100, 0.200, 0.400, 0.400, 0.400)
    for attempt in range(8):
        if attempt:
            time.sleep(delays[attempt - 1])
        try:
            if (os.environ.get('PROJECT_MEMORY_FAIL_INDEX_REPLACE') and
                    os.path.basename(destination) == 'INDEX.md'):
                raise OSError('injected INDEX replacement failure')
            os.replace(source, destination)
            return
        except OSError as error:
            winerror = getattr(error, 'winerror', None)
            retryable = isinstance(error, PermissionError) or winerror in (5, 32, 33)
            if attempt == 7 or not retryable:
                raise


def _fsync_parent(path):
    parent = os.path.dirname(os.path.abspath(path))
    try:
        descriptor = os.open(parent, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        # Directory handles are unsupported on some platforms.
        pass
    finally:
        os.close(descriptor)


def atomic_write_text(path, content, mode=0o600, owner_db_path=None):
    """Write text with file fsync, owned replacement, and final directory fsync."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', dir=parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        if owner_db_path:
            assert_lock_owner(owner_db_path)
        _replace_with_retry(tmp, path)
        _fsync_parent(path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def atomic_write_json(path, payload, mode=0o600):
    atomic_write_text(path, json.dumps(payload, sort_keys=True, indent=2,
                                       ensure_ascii=False) + '\n', mode=mode)


def _streamed_atomic_copy(source, destination, owner_db_path=None, mode=None):
    """Stream source into a same-directory stage and atomically replace destination."""
    parent = os.path.dirname(os.path.abspath(destination))
    os.makedirs(parent, exist_ok=True)
    fd, stage = tempfile.mkstemp(prefix='.' + os.path.basename(destination) + '.', dir=parent)
    try:
        with open(source, 'rb') as source_handle, os.fdopen(fd, 'wb') as stage_handle:
            shutil.copyfileobj(source_handle, stage_handle, length=1024 * 1024)
            stage_handle.flush()
            os.fsync(stage_handle.fileno())
        if mode is None:
            try:
                mode = os.stat(destination).st_mode & 0o777
            except OSError:
                mode = 0o600
        os.chmod(stage, mode)
        if owner_db_path:
            assert_lock_owner(owner_db_path)
        _replace_with_retry(stage, destination)
        _fsync_parent(destination)
    finally:
        if os.path.exists(stage):
            os.remove(stage)


_SECRET_KEY_RE = re.compile(
    r'(?:pass(?:word)?|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|'
    r'authorization|cookie|private[_-]?key|session[_-]?cookie|bank(?:ing)?|iban|swift|'
    r'account[_-]?number|ssn|social[_-]?security|personal[_-]?id|national[_-]?id|'
    r'passport|tax[_-]?id|credit[_-]?card)', re.IGNORECASE
)
_SECRET_VALUE_PATTERNS = (
    re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----',
               re.IGNORECASE | re.DOTALL),
    re.compile(r'\bBearer\s+[A-Za-z0-9._~+/=-]{12,}', re.IGNORECASE),
    re.compile(r'(?i)\b(?:api[_-]?key|password|secret|token)\s*[:=]\s*'
               r'(["\']?)[^\s,"\']{8,}\1'),
    re.compile(r'(?i)\b(?:https?|postgres(?:ql)?|mysql)://[^\s/@:]+:[^\s/@]+@'),
    re.compile(r'(?i)\bhttps?://[^\s/@]+@'),
    re.compile(r'\bsk-[A-Za-z0-9_-]{16,}\b'),
    re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'),
    re.compile(r'\bAKIA[0-9A-Z]{16}\b'),
    re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b'),
    re.compile(r'\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}\b'),
    re.compile(r'(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)'),
)


def redact_text(value):
    text = str(value)
    for pattern in _SECRET_VALUE_PATTERNS:
        text = pattern.sub('[REDACTED]', text)
    return text


def redact_value(value, key=None):
    """Recursively redact secrets before any continuity persistence or projection."""
    if key and _SECRET_KEY_RE.search(str(key)):
        return '[REDACTED]'
    if isinstance(value, dict):
        return {str(k): redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(v) for v in value]
    if isinstance(value, tuple):
        return [redact_value(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def canonical_json(payload):
    return json.dumps(payload, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False)


def payload_hash(payload):
    raw = canonical_json(payload).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def ensure_continuity_config(db_dir):
    """Add missing v6 keys without changing any value the user already set."""
    path = os.path.join(db_dir, 'config.yaml')
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read()
    except OSError:
        text = ('project_name: "Project Memory"\n'
                'goal: "Preserve durable history and unfinished working state."\n'
                'stack: "Python, SQLite, markdown"\n')

    existing = read_config_block(db_dir, 'continuity') if os.path.exists(path) else {}
    if re.search(r'^\s*continuity:\s*$', text, re.MULTILINE):
        missing = [(k, v) for k, v in CONTINUITY_DEFAULTS.items() if k not in existing]
        if not missing:
            return False
        lines = text.splitlines()
        start = next(i for i, line in enumerate(lines)
                     if re.match(r'^\s*continuity:\s*$', line))
        base = len(lines[start]) - len(lines[start].lstrip())
        end = start + 1
        while end < len(lines):
            line = lines[end]
            if line.strip() and len(line) - len(line.lstrip()) <= base:
                break
            end += 1
        additions = [f"{' ' * (base + 2)}{k}: {_yaml_value(v)}" for k, v in missing]
        lines[end:end] = additions
        updated = '\n'.join(lines) + ('\n' if text.endswith('\n') else '')
    else:
        block = ['continuity:'] + [
            f'  {k}: {_yaml_value(v)}' for k, v in CONTINUITY_DEFAULTS.items()
        ]
        updated = text.rstrip() + '\n\n' + '\n'.join(block) + '\n'
    atomic_write_text(path, updated)
    return True


# ── Write lock (protects against concurrent sessions clobbering the DB) ────

def _lock_path(db_path):
    return db_path + '.lock'


_LOCK_TOKENS = {}


def _read_lock_payload(lock):
    try:
        with open(lock, encoding='utf-8') as handle:
            payload = json.load(handle)
        if isinstance(payload, dict) and payload.get('nonce'):
            return payload
    except (OSError, ValueError):
        return None
    return None


def acquire_lock(db_path):
    """Create an owned nonce lock. Only a matching owner may refresh or release it."""
    lock = _lock_path(db_path)
    for _ in range(2):
        now = utc_now()
        token = {
            'nonce': secrets.token_hex(16),
            'pid': os.getpid(),
            'hostname': socket.gethostname(),
            'created_ts': now,
            'heartbeat_ts': now,
        }
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, (canonical_json(token) + '\n').encode('utf-8'))
                os.fsync(fd)
            finally:
                os.close(fd)
            _LOCK_TOKENS[os.path.abspath(lock)] = token
            return token
        except FileExistsError:
            existing = _read_lock_payload(lock)
            heartbeat = _parse_utc(existing.get('heartbeat_ts')) if existing else None
            if heartbeat:
                age = (datetime.now(timezone.utc) - heartbeat).total_seconds()
            else:
                try:
                    age = time.time() - os.path.getmtime(lock)
                except OSError:
                    continue
            if age > LOCK_STALE_SECONDS:
                try:
                    current = _read_lock_payload(lock)
                    if existing and current and current.get('nonce') != existing.get('nonce'):
                        continue
                    os.remove(lock)
                except OSError:
                    pass
                continue
            print(f"[lock] Write blocked: {lock} is held by another process "
                  f"(age {int(age)}s). Another chat session may be writing to this "
                  f"memory right now. If you are sure none is, delete the lock file "
                  f"and retry.", file=sys.stderr)
            return None
    return None


def _lock_token(db_path, token=None):
    return token or _LOCK_TOKENS.get(os.path.abspath(_lock_path(db_path)))


def assert_lock_owner(db_path, token=None):
    token = _lock_token(db_path, token)
    current = _read_lock_payload(_lock_path(db_path))
    if not token or not current or current.get('nonce') != token.get('nonce'):
        raise RuntimeError(f'lock ownership lost for {_lock_path(db_path)}')
    return token


def refresh_lock_heartbeat(db_path, token=None):
    token = assert_lock_owner(db_path, token)
    token = dict(token)
    token['heartbeat_ts'] = utc_now()
    lock = _lock_path(db_path)
    parent = os.path.dirname(os.path.abspath(lock))
    fd, temporary = tempfile.mkstemp(prefix='.' + os.path.basename(lock) + '.', dir=parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(canonical_json(token) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        assert_lock_owner(db_path)
        os.replace(temporary, lock)
        _LOCK_TOKENS[os.path.abspath(lock)] = token
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return token


def release_lock(db_path, token=None):
    lock = _lock_path(db_path)
    token = _lock_token(db_path, token)
    try:
        current = _read_lock_payload(lock)
        if token and current and current.get('nonce') == token.get('nonce'):
            os.remove(lock)
    except OSError:
        pass
    _LOCK_TOKENS.pop(os.path.abspath(lock), None)


def lock_held_by_other(db_path):
    """True when a live lock file belongs to some other process."""
    lock = _lock_path(db_path)
    payload = _read_lock_payload(lock)
    try:
        age = time.time() - os.path.getmtime(lock)
    except OSError:
        return False
    if age > LOCK_STALE_SECONDS:
        return False
    owned = _lock_token(db_path)
    if owned and payload and payload.get('nonce') == owned.get('nonce'):
        return False
    return True


# ── Journal hygiene (SPEC §10b — from a real data-loss incident) ───────────
#
# SQLite keeps its rollback journal / write-ahead log in sidecar files next to the
# database. Copy-operate-writeback replaces memory.sqlite wholesale and never touches
# those sidecars, so a journal left behind by a crash goes STALE: it still describes an
# older database. The next process to open the file directly sees a "hot" journal and
# dutifully rolls the database back — which is how a live memory was rolled back to
# empty on first direct open. The -shm sidecar is different: SQLite documents it as a
# transient WAL index with no database content, rebuilt from the WAL during recovery.
#
# The obvious fix — always delete the sidecars — is wrong, and testing proved it: a
# journal from a genuine mid-transaction crash is a real recovery point, and throwing
# it away leaves the database failing an integrity check. Both situations look
# identical from the outside.
#
# So we decide by experiment, on COPIES, never on the live file: open one copy with the
# sidecars (what SQLite would do) and one without, and compare. Discard the journal only
# when discarding it yields a healthy database AND keeping it would lose records. When
# the journal is a legitimate recovery point, leave it alone and let SQLite do its job.
# Potential recovery data is never deleted outright: discarded -journal and -wal files
# are moved aside for forensics. A -shm file is rebuildable derived state, so it is
# removed rather than pointlessly accumulating 32 KiB quarantine copies.

JOURNAL_SUFFIXES = ('-journal', '-wal', '-shm')
_COUNTED_TABLES = ('steps', 'tasks', 'decisions', 'artifacts', 'sessions')


def _trial_open(path):
    """Open a candidate database. Returns (healthy, record_count)."""
    try:
        con = sqlite3.connect(path)
        try:
            if con.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                return False, -1
            total = 0
            for table in _COUNTED_TABLES:
                try:
                    total += con.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                except sqlite3.DatabaseError:
                    pass
            return True, total
        finally:
            con.close()
    except sqlite3.DatabaseError:
        return False, -1


def _neutralise_sidecars(paths):
    """Safely clear sidecars according to whether they can carry recovery data.

    Rollback journals and WAL files may contain the only copy of a transaction, so a
    non-empty one is quarantined. SQLite's -shm file is only a transient WAL index; it
    contains no database content and is reconstructed from the WAL, so no backup helps.
    """
    actions = []
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    for path in paths:
        try:
            basename = os.path.basename(path)
            if path.endswith('-shm'):
                os.remove(path)
                actions.append(('derived',
                                f'{basename} removed (rebuildable WAL index; '
                                f'contains no database content)'))
            elif os.path.getsize(path) == 0:
                os.remove(path)
                actions.append(('empty', f'{basename} removed (was empty)'))
            else:
                dest = f'{path}.stale-{stamp}.bak'
                shutil.move(path, dest)
                actions.append(('cleared',
                                f'{basename} -> {os.path.basename(dest)}'))
        except OSError as e:
            actions.append(('FAILED to clear', f'{os.path.basename(path)}: {e}'))
    return actions


def _report(actions, when):
    for action, detail in actions:
        stream = sys.stderr
        print(f"[journal] {action}: {detail} ({when})", file=stream)
    return actions


def clear_stray_journals(db_path, when='after writeback', only_empty=False):
    """Clear sidecars AFTER we have finished writing.

    Following a writeback the main file has been replaced wholesale, so any sidecar
    describes a database that no longer exists and must go. Following a direct close
    the WAL has just been checkpointed, so pass only_empty=True: a non-empty one would
    mean the checkpoint failed, and it still holds committed data.
    """
    if lock_held_by_other(db_path):
        return []
    present = [db_path + s for s in JOURNAL_SUFFIXES if os.path.exists(db_path + s)]
    if only_empty:
        # A failed checkpoint may leave a non-empty WAL carrying committed data. Keep
        # it. Its -shm companion is still only an index and is always rebuildable.
        present = [p for p in present if p.endswith('-shm') or os.path.getsize(p) == 0]
    return _report(_neutralise_sidecars(present), when) if present else []


def resolve_stray_journals(db_path, when='before open'):
    """Decide what to do about sidecar files found beside a database we are about to
    open. Returns a list of (action, detail)."""
    if lock_held_by_other(db_path):
        return [('skipped', 'another process holds the write lock')]
    present = [db_path + s for s in JOURNAL_SUFFIXES if os.path.exists(db_path + s)]
    if not present:
        return []
    data_sidecars = [p for p in present if not p.endswith('-shm')]
    if not data_sidecars:
        # The WAL index carries no database content. Trial-opening it would add no
        # safety and used to create a misleading .shm.stale-*.bak on every helper swap.
        return _report(_neutralise_sidecars(present), when)
    if not os.path.exists(db_path) or os.path.getsize(db_path) == 0:
        return _report(_neutralise_sidecars(present), when)  # nothing to protect
    if all(os.path.getsize(p) == 0 for p in data_sidecars):
        # A normal SHM is 32 KiB even when its WAL carries no frames. Only the
        # data-bearing sidecars decide whether a recovery trial is necessary.
        return _report(_neutralise_sidecars(present), when)  # nothing they could restore

    tmpdir = tempfile.mkdtemp(prefix='memory-journal-trial-')
    try:
        with_sidecars = os.path.join(tmpdir, 'with.sqlite')
        shutil.copy2(db_path, with_sidecars)
        for path in present:
            shutil.copy2(path, with_sidecars + path[len(db_path):])
        ok_with, n_with = _trial_open(with_sidecars)

        without = os.path.join(tmpdir, 'without.sqlite')
        shutil.copy2(db_path, without)
        ok_without, n_without = _trial_open(without)
    except OSError as e:
        return _report([('kept', f'could not evaluate the journal ({e}) -- '
                                 f'leaving it for SQLite to handle')], when)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # Clear whenever discarding is at least as good: a sidecar that restores nothing is
    # pure future hazard. Keep only when it genuinely carries records (an uncheckpointed
    # WAL does) or when the database needs it to be consistent.
    if ok_without and (not ok_with or n_without >= n_with):
        if not ok_with:
            why = 'replaying it leaves the database failing an integrity check'
        elif n_without > n_with:
            why = (f'replaying it would roll the database back to {n_with} record(s); '
                   f'discarding it keeps {n_without}')
        else:
            why = f'it restores nothing the database does not already have ({n_with} record(s))'
        actions = [('stale', why)] + _neutralise_sidecars(present)
        return _report(actions, when)

    if ok_with:
        return _report([('kept', f'a genuine recovery point holding {n_with - n_without} '
                                 f'more record(s) -- letting SQLite replay it')], when)

    return _report([('kept', 'the database is damaged with OR without the journal -- '
                             'changing nothing. Restore from memory.sqlite.bak.')], when)


def journal_actions(conn):
    """Sidecar files dealt with when this connection was opened."""
    return _conn_meta.get(id(conn), {}).get('journal_actions', [])


def journal_findings(conn):
    """Group this connection's journal actions by kind, for reporting."""
    acts = journal_actions(conn)
    return {
        'stale': [d for a, d in acts if a == 'stale'],
        'cleared': [d for a, d in acts if a == 'cleared'],
        'empty': [d for a, d in acts if a == 'empty'],
        'derived': [d for a, d in acts if a == 'derived'],
        'kept': [d for a, d in acts if a == 'kept'],
        'skipped': [d for a, d in acts if a == 'skipped'],
        'failed': [d for a, d in acts if a.startswith('FAILED')],
    }


# ── Connection management (copy-operate-writeback for FUSE mounts) ─────────

_conn_meta = {}


def _ensure_fts(conn):
    """Create the FTS5 table if the runtime supports FTS5. Returns True if usable."""
    try:
        conn.execute(FTS_SCHEMA)
        return True
    except sqlite3.OperationalError:
        return False


def fts_available(conn):
    """True when mem_fts exists and is queryable (tier 1 available)."""
    try:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE name = 'mem_fts'"
        ).fetchone()
        if not row:
            return False
        conn.execute("SELECT count(*) FROM mem_fts").fetchone()
        return True
    except sqlite3.DatabaseError:
        return False


def direct_io_enabled(explicit=None):
    """Direct IO: operate on the real DB with WAL journaling instead of copy-writeback.

    The CLI defaults to copy-operate-writeback because it may be running on a FUSE
    mount inside a sandbox, where SQLite's locking is unreliable. A host-side MCP
    server has real file access and should use WAL — hence the switch.
    """
    if explicit is not None:
        return bool(explicit)
    return os.environ.get('MEMORY_DIRECT_IO', '').strip().lower() in ('1', 'true', 'yes', 'on')


def get_conn(db_path, direct_io=False):
    """Open a DB connection.

    direct_io=False (CLI default): copy-operate-writeback, safe on FUSE mounts.
    direct_io=True  (MCP server):  the real file, WAL journaling, OS file locks.
    """
    if direct_io:
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        # MUST happen before the first open: SQLite replays a hot journal on connect.
        acts = resolve_stray_journals(db_path, 'before direct open')
        conn = sqlite3.connect(db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        conn.execute('PRAGMA busy_timeout=30000')
        _conn_meta[id(conn)] = {'original': db_path, 'tmp': None, 'direct': True,
                                'backed_up': False, 'journal_actions': acts}
        _bootstrap_tables(conn, db_path)
        return conn

    acts = resolve_stray_journals(db_path, 'before copy')
    tmp_fd, tmp_path = tempfile.mkstemp(suffix='.sqlite')
    os.close(tmp_fd)
    if os.path.exists(db_path) and os.path.getsize(db_path) > 0:
        shutil.copy2(db_path, tmp_path)
        # If a sidecar was judged a genuine recovery point, it has to travel with the
        # copy — otherwise we would read the unrecovered file and get a different
        # database from the one SQLite would give anyone else.
        if any(a == 'kept' for a, _ in acts):
            for suffix in JOURNAL_SUFFIXES:
                if os.path.exists(db_path + suffix):
                    try:
                        shutil.copy2(db_path + suffix, tmp_path + suffix)
                    except OSError:
                        pass

    conn = sqlite3.connect(tmp_path)
    conn.row_factory = sqlite3.Row
    _conn_meta[id(conn)] = {'original': db_path, 'tmp': tmp_path, 'direct': False,
                            'backed_up': False, 'journal_actions': acts}
    _bootstrap_tables(conn, db_path)
    return conn


def _bootstrap_tables(conn, db_path):
    """Create missing tables. Identical in both IO modes."""
    # Bootstrap tables if missing: prefer schema.sql, fall back to embedded schema
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()]
    if 'sessions' not in tables:
        schema_path = os.path.join(os.path.dirname(db_path), 'schema.sql')
        if os.path.exists(schema_path):
            with open(schema_path) as f:
                conn.executescript(f.read())
            print(f"[memory_db] Initialized tables from {schema_path}")
        else:
            conn.executescript(DEFAULT_SCHEMA)
            print("[memory_db] Initialized tables from embedded schema")

    # Ensure every table exists even on older DBs (v1 has no meta and no files table).
    # Everything in DEFAULT_SCHEMA is CREATE ... IF NOT EXISTS, so this is idempotent and
    # never alters an existing table — column-level upgrades are `migrate`'s job.
    conn.executescript(DEFAULT_SCHEMA)


def backup_before_write(db_path):
    """Refresh the .bak with the pre-write state (direct-IO path).

    Copy-writeback does this in finish_conn from the untouched original; in direct IO
    the original IS the working file, so the copy has to happen up front.
    """
    if not os.path.exists(db_path) or os.path.getsize(db_path) == 0:
        return False
    try:
        shutil.copy2(db_path, db_path + '.bak')
        return True
    except OSError as e:
        print(f"[backup] WARNING: could not update .bak: {e}", file=sys.stderr)
        return False


def _checkpoint(conn):
    """Flush progress durably mid-command (interrupt safety for the reindex commands)."""
    meta = _conn_meta.get(id(conn))
    if not meta:
        return
    conn.commit()
    if meta.get('direct'):
        try:
            result = conn.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
            if result and result[0]:
                print('[direct-io] WARNING: WAL checkpoint is busy; committed WAL '
                      'was preserved.', file=sys.stderr)
        except sqlite3.DatabaseError as error:
            print(f'[direct-io] WARNING: WAL checkpoint failed; committed WAL was '
                  f'preserved: {error}', file=sys.stderr)
        return
    original, tmp = meta.get('original'), meta.get('tmp')
    if not original or not tmp:
        return
    if not meta.get('backed_up'):
        if os.path.exists(original) and os.path.getsize(original) > 0:
            try:
                shutil.copy2(original, original + '.bak')
            except OSError as e:
                print(f"[backup] WARNING: could not update .bak: {e}", file=sys.stderr)
        meta['backed_up'] = True
    refresh_lock_heartbeat(original)
    _streamed_atomic_copy(tmp, original, owner_db_path=original)
    clear_stray_journals(original, 'after checkpoint writeback')


def finish_conn(conn, wrote_data=False):
    """Close connection; back up the original, then write back if data changed."""
    meta = _conn_meta.pop(id(conn), {})
    original = meta.get('original')
    tmp = meta.get('tmp')

    if meta.get('direct'):
        # WAL is checkpointed into the main file on every write, so a CLI process
        # using copy-writeback never sees a half-written database.
        try:
            if wrote_data:
                conn.commit()
                result = conn.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                if result and result[0]:
                    print('[direct-io] WARNING: WAL checkpoint is busy; committed WAL '
                          'was preserved.', file=sys.stderr)
        except sqlite3.DatabaseError as e:
            print(f"[direct-io] WARNING: checkpoint failed: {e}", file=sys.stderr)
        conn.close()
        # After close, a truncated -wal/-shm may linger; leaving them invites the
        # same staleness hazard for the next reader.
        clear_stray_journals(original, 'after direct close', only_empty=True)
        return

    if wrote_data and original and tmp:
        # Safety net: refresh .bak with the pre-write state before overwriting.
        # Skipped when a checkpoint already captured the pre-write state.
        if not meta.get('backed_up') and os.path.exists(original) and os.path.getsize(original) > 0:
            try:
                shutil.copy2(original, original + '.bak')
            except OSError as e:
                print(f"[backup] WARNING: could not update .bak: {e}", file=sys.stderr)
        conn.commit()
        refresh_lock_heartbeat(original)
        _streamed_atomic_copy(tmp, original, owner_db_path=original)
        # The file we just replaced must not be left with someone else's journal
        # describing its previous contents.
        clear_stray_journals(original, 'after writeback')
    conn.close()
    if tmp and os.path.exists(tmp):
        os.remove(tmp)


# ── Continuity connection management (separate DB and lock) ───────────────

_continuity_conn_meta = {}


def continuity_db_path(db_path):
    return os.path.join(os.path.dirname(os.path.abspath(db_path)),
                        'runtime', 'continuity.sqlite')


def _continuity_runtime_dir(db_path):
    return os.path.dirname(continuity_db_path(db_path))


def _ensure_private_dir(path):
    os.makedirs(path, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _continuity_bootstrap(conn):
    conn.executescript(CONTINUITY_SCHEMA)
    now = utc_now()
    for key, value in (
        ('schema_version', CONTINUITY_SCHEMA_VERSION),
        ('created_utc', now),
        ('skill_version', SKILL_VERSION),
        ('timestamp_policy', 'db=UTC, projections=local+offset'),
        ('last_gc_utc', ''),
    ):
        conn.execute(
            "INSERT INTO continuity_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO NOTHING", (key, value)
        )
    conn.execute(
        "UPDATE continuity_meta SET value = ? WHERE key = 'skill_version'",
        (SKILL_VERSION,)
    )


def _open_continuity_db(path, direct_io=False, create=False, write=False,
                        preserve_existing_backup=False):
    if not os.path.exists(path) and not create:
        return None
    parent = os.path.dirname(path)
    if create or write:
        _ensure_private_dir(parent)
        _ensure_private_dir(os.path.join(parent, 'sessions'))
        _ensure_private_dir(os.path.join(parent, 'agents'))
        _ensure_private_dir(os.path.join(parent, 'pending'))

    if direct_io:
        acts = resolve_stray_journals(path, 'before continuity direct open')
        if (write and not preserve_existing_backup and os.path.exists(path) and
                os.path.getsize(path) > 0):
            try:
                shutil.copy2(path, path + '.bak')
                os.chmod(path + '.bak', 0o600)
            except OSError as e:
                print(f'[continuity backup] WARNING: {e}', file=sys.stderr)
        conn = sqlite3.connect(path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        conn.execute('PRAGMA busy_timeout=10000')
        _continuity_conn_meta[id(conn)] = {
            'original': path, 'tmp': None, 'direct': True, 'backed_up': write,
            'journal_actions': acts,
            'preserve_existing_backup': preserve_existing_backup,
        }
    else:
        acts = resolve_stray_journals(path, 'before continuity copy')
        fd, tmp = tempfile.mkstemp(suffix='.continuity.sqlite')
        os.close(fd)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            shutil.copy2(path, tmp)
            if any(a == 'kept' for a, _ in acts):
                for suffix in JOURNAL_SUFFIXES:
                    if os.path.exists(path + suffix):
                        try:
                            shutil.copy2(path + suffix, tmp + suffix)
                        except OSError:
                            pass
        conn = sqlite3.connect(tmp, timeout=10.0)
        conn.row_factory = sqlite3.Row
        _continuity_conn_meta[id(conn)] = {
            'original': path, 'tmp': tmp, 'direct': False, 'backed_up': False,
            'journal_actions': acts,
            'preserve_existing_backup': preserve_existing_backup,
        }

    if create or write:
        try:
            _continuity_bootstrap(conn)
        except Exception:
            _finish_continuity_db(conn, wrote_data=False)
            raise
    return conn


def _finish_continuity_db(conn, wrote_data=False):
    if conn is None:
        return
    meta = _continuity_conn_meta.pop(id(conn), {})
    original, tmp = meta.get('original'), meta.get('tmp')
    if meta.get('direct'):
        try:
            if wrote_data:
                conn.commit()
                conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except sqlite3.DatabaseError as e:
            print(f'[continuity direct-io] WARNING: checkpoint failed: {e}',
                  file=sys.stderr)
        conn.close()
        clear_stray_journals(original, 'after continuity direct close', only_empty=True)
        try:
            if original and os.path.exists(original):
                os.chmod(original, 0o600)
        except OSError:
            pass
        return

    conn.close()
    if wrote_data and original and tmp:
        if (not meta.get('preserve_existing_backup') and os.path.exists(original) and
                os.path.getsize(original) > 0):
            try:
                shutil.copy2(original, original + '.bak')
                os.chmod(original + '.bak', 0o600)
            except OSError as e:
                print(f'[continuity backup] WARNING: {e}', file=sys.stderr)
        with open(tmp, 'rb') as src:
            data = src.read()
        parent = os.path.dirname(original)
        fd, staged = tempfile.mkstemp(prefix='.continuity.sqlite.', dir=parent)
        try:
            with os.fdopen(fd, 'wb') as dst:
                dst.write(data)
                dst.flush()
                try:
                    os.fsync(dst.fileno())
                except OSError:
                    pass
            try:
                os.chmod(staged, 0o600)
            except OSError:
                pass
            os.replace(staged, original)
        finally:
            if os.path.exists(staged):
                try:
                    os.remove(staged)
                except OSError:
                    pass
        clear_stray_journals(original, 'after continuity writeback')
    if tmp and os.path.exists(tmp):
        os.remove(tmp)


def _continuity_open(args, write=False, create=False):
    cfg = continuity_config(os.path.dirname(args.db_path), warn=True)
    if not cfg['enabled']:
        return None, continuity_db_path(args.db_path), False, cfg
    path = continuity_db_path(args.db_path)
    if write or create:
        _ensure_private_dir(os.path.dirname(path))
    locked = False
    if write:
        if not acquire_lock(path):
            return None, path, False, cfg
        locked = True
    direct = direct_io_enabled(getattr(args, '_direct_io',
                                       getattr(args, 'direct_io', None)))
    try:
        preserve_backup = bool(
            getattr(args, 'command', None) == 'upgrade' and
            os.path.exists(path + '.bak')
        )
        conn = _open_continuity_db(
            path, direct_io=direct, create=create, write=write,
            preserve_existing_backup=preserve_backup
        )
    except sqlite3.DatabaseError as error:
        # Recovery is plane-local and only occurs on a write-capable operation. A
        # healthcheck/read never mutates a corrupt database behind the user's back.
        recovered = False
        backup = path + '.bak'
        if write and os.path.exists(backup) and _sqlite_file_quickcheck(backup):
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            quarantine = path + f'.corrupt-{stamp}.bak'
            try:
                if os.path.exists(path):
                    shutil.move(path, quarantine)
                shutil.copy2(backup, path)
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
                conn = _open_continuity_db(
                    path, direct_io=direct, create=create, write=write,
                    preserve_existing_backup=preserve_backup
                )
                _cmeta_set(
                    conn, 'recovery_count',
                    int(_cmeta_get(conn, 'recovery_count') or 0) + 1
                )
                conn.commit()
                recovered = True
                print(f'[continuity recovery] restored continuity.sqlite.bak; '
                      f'corrupt file preserved as {os.path.basename(quarantine)}',
                      file=sys.stderr)
            except (OSError, sqlite3.DatabaseError) as recovery_error:
                print(f'[continuity recovery] backup restore failed: {recovery_error}',
                      file=sys.stderr)
        if write and not recovered and os.path.exists(path):
            # The continuity plane is provisional. Preserve the corrupt bytes, then
            # start a clean plane so pending JSON, CURRENT.md, durable history and the
            # workspace can drive an honest semantic-missing recovery.
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            quarantine = path + f'.corrupt-{stamp}-unrestorable.bak'
            try:
                shutil.move(path, quarantine)
                conn = _open_continuity_db(
                    path, direct_io=direct, create=True, write=True,
                    preserve_existing_backup=preserve_backup
                )
                _cmeta_set(conn, 'recovery_count', 1)
                _cmeta_set(conn, 'recovery_source', 'fresh_after_corruption')
                conn.commit()
                recovered = True
                print(f'[continuity recovery] no valid backup; corrupt file preserved '
                      f'as {os.path.basename(quarantine)} and a fresh provisional '
                      'plane was created', file=sys.stderr)
            except (OSError, sqlite3.DatabaseError) as recovery_error:
                print(f'[continuity recovery] fresh-plane recovery failed: '
                      f'{recovery_error}', file=sys.stderr)
        if not recovered:
            print(f'[continuity] database unavailable: {error}', file=sys.stderr)
            if locked:
                release_lock(path)
            if not write:
                raise
            return None, path, False, cfg
    except Exception:
        if locked:
            release_lock(path)
        raise
    return conn, path, locked, cfg


def _sqlite_file_quickcheck(path):
    """Validate a SQLite file through a disposable copy, never its live sidecars."""
    fd, trial = tempfile.mkstemp(suffix='.sqlite')
    os.close(fd)
    try:
        shutil.copy2(path, trial)
        conn = sqlite3.connect(trial)
        try:
            return conn.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        finally:
            conn.close()
    except (OSError, sqlite3.DatabaseError):
        return False
    finally:
        try:
            os.remove(trial)
        except OSError:
            pass


def _continuity_close(conn, path, locked, wrote_data=False):
    try:
        _finish_continuity_db(conn, wrote_data=wrote_data)
    finally:
        if locked:
            release_lock(path)


def _cmeta_get(conn, key):
    row = conn.execute('SELECT value FROM continuity_meta WHERE key = ?', (key,)).fetchone()
    return row['value'] if row else None


def _cmeta_set(conn, key, value):
    conn.execute(
        'INSERT INTO continuity_meta (key, value) VALUES (?, ?) '
        'ON CONFLICT(key) DO UPDATE SET value = excluded.value',
        (key, str(value))
    )


def _read_json_file(path, label='JSON input'):
    try:
        with open(path, encoding='utf-8') as f:
            value = json.load(f)
    except OSError as e:
        raise ValueError(f'{label}: cannot read {path}: {e}') from e
    except ValueError as e:
        raise ValueError(f'{label}: invalid JSON in {path}: {e}') from e
    if not isinstance(value, dict):
        raise ValueError(f'{label}: expected a JSON object')
    return value


def _latest_project_session(conn):
    row = conn.execute(
        'SELECT session_id FROM sessions ORDER BY start_ts DESC LIMIT 1'
    ).fetchone()
    return row['session_id'] if row else None


def _host_session_values(conn, args, event=None):
    event = event or {}
    host = (getattr(args, 'host', None) or event.get('host') or
            os.environ.get('PROJECT_MEMORY_HOST') or 'portable').strip().lower()
    host_id = (getattr(args, 'host_session_id', None) or event.get('host_session_id') or
               event.get('session_id') or event.get('thread_id'))
    project_session = _latest_project_session(conn)
    if not host_id:
        host_id = project_session or ('local-' + hashlib.sha256(
            os.path.realpath(args.db_path).encode()).hexdigest()[:16])
    host_id = redact_text(str(host_id))[:300]
    return host, host_id, f'{host}:{host_id}', project_session


def _safe_key(value):
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', str(value)).strip('._-')
    if not cleaned:
        cleaned = hashlib.sha256(str(value).encode()).hexdigest()[:16]
    if len(cleaned) > 120:
        digest = hashlib.sha256(cleaned.encode()).hexdigest()[:12]
        cleaned = cleaned[:100] + '-' + digest
    return cleaned


def _ensure_host_and_agent(cconn, dconn, args, event=None):
    event = event or {}
    host, host_id, key, project_session = _host_session_values(dconn, args, event)
    agent_id = str(getattr(args, 'agent_id', None) or event.get('agent_id') or 'root')
    agent_type = str(getattr(args, 'agent_type', None) or event.get('agent_type') or
                     ('root' if agent_id == 'root' else 'subagent'))
    model = getattr(args, 'model', None) or event.get('model')
    now = utc_now()
    cconn.execute(
        """INSERT INTO host_sessions
           (host_session_key, host, host_session_id, project_session_id, model,
            created_ts, updated_ts, compaction_generation, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'active')
           ON CONFLICT(host_session_key) DO UPDATE SET
             project_session_id = COALESCE(excluded.project_session_id,
                                           host_sessions.project_session_id),
             model = COALESCE(excluded.model, host_sessions.model),
             updated_ts = excluded.updated_ts, status = 'active'""",
        (key, host, host_id, project_session, model, now, now)
    )
    cconn.execute(
        """INSERT INTO agent_state
           (host_session_key, agent_id, agent_type, last_checkpoint_id,
            last_durable_step_id, tool_calls_since_checkpoint, checkpoint_due,
            resume_required, compaction_generation, updated_ts)
           VALUES (?, ?, ?, NULL, ?, 0, 0, 0, 0, ?)
           ON CONFLICT(host_session_key, agent_id) DO UPDATE SET
             agent_type = excluded.agent_type,
             last_durable_step_id = COALESCE(agent_state.last_durable_step_id,
                                             excluded.last_durable_step_id),
             updated_ts = excluded.updated_ts""",
        (key, agent_id, agent_type, _last_step_id(dconn), now)
    )
    return key, agent_id, agent_type


def _next_continuity_id(conn, table, column, prefix):
    return _next_id(conn, table, column, prefix)


# ── ID helpers (numeric ordering — safe past 9999) ─────────────────────────

def _next_id(conn, table, col, prefix):
    """Next id for a prefix, using numeric MAX so STEP-10000 sorts after STEP-9999."""
    row = conn.execute(
        f"SELECT MAX(CAST(substr({col}, {len(prefix) + 1}) AS INTEGER)) AS n "
        f"FROM {table} WHERE {col} LIKE ?",
        (prefix + '%',)
    ).fetchone()
    n = (row['n'] or 0) + 1
    return f"{prefix}{n:04d}"


def _last_step_id(conn):
    row = conn.execute(
        "SELECT step_id FROM steps "
        "ORDER BY CAST(substr(step_id, 6) AS INTEGER) DESC LIMIT 1"
    ).fetchone()
    return row['step_id'] if row else None


# ── Column presence helpers (pre-migration read paths must not crash) ──────

def _has_column(conn, table, column):
    try:
        return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})").fetchall())
    except sqlite3.DatabaseError:
        return False


def _has_table(conn, table):
    try:
        return conn.execute(
            "SELECT name FROM sqlite_master WHERE name = ?", (table,)
        ).fetchone() is not None
    except sqlite3.DatabaseError:
        return False


def _index_trigger_names():
    return [
        f'trg_index_dirty_{table}_{suffix}'
        for table in INDEX_SOURCE_TABLES
        for suffix in ('ai', 'au', 'ad')
    ]


def _index_schema_current(conn):
    if not all(_has_table(conn, name) for name in (
        'index_snapshot', 'index_item_policy', 'index_projection_state'
    )):
        return False
    present = {
        row['name'] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
    }
    return set(_index_trigger_names()).issubset(present)


def _install_index_schema_v6(conn):
    """Install projection tables and the exact 21 dirty-state triggers."""
    conn.executescript(INDEX_SCHEMA_V6)
    operations = (
        ('ai', 'INSERT', 'insert'),
        ('au', 'UPDATE', 'update'),
        ('ad', 'DELETE', 'delete'),
    )
    for table in INDEX_SOURCE_TABLES:
        for suffix, operation, reason in operations:
            name = f'trg_index_dirty_{table}_{suffix}'
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS {name}
                AFTER {operation} ON {table}
                BEGIN
                  UPDATE index_projection_state
                  SET source_revision = source_revision + 1,
                      dirty_ts = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                      dirty_reason = '{table}:{reason}'
                  WHERE singleton = 1;
                END
            """)


def _mark_index_dirty(conn, reason):
    if not _has_table(conn, 'index_projection_state'):
        return
    conn.execute(
        """UPDATE index_projection_state
           SET source_revision = source_revision + 1,
               dirty_ts = ?, dirty_reason = ?
           WHERE singleton = 1""",
        (utc_now(), _clip(redact_text(reason), 160)),
    )


def _index_projection_state(conn):
    if not _has_table(conn, 'index_projection_state'):
        return None
    return conn.execute(
        'SELECT * FROM index_projection_state WHERE singleton = 1'
    ).fetchone()


# ── Tags ───────────────────────────────────────────────────────────────────

def normalize_tags(raw):
    """'JWT, Auth  login' -> 'jwt, auth, login'. Lowercase, deduped, order preserved."""
    if not raw:
        return None
    parts = re.split(r'[,\s]+', str(raw).strip())
    seen, out = set(), []
    for p in parts:
        t = p.strip().lower()
        if not t or t in seen:
            continue
        seen.add(t)
        out.append(t)
    return ', '.join(out) if out else None


# ── FTS5 index ─────────────────────────────────────────────────────────────

def _fts_upsert(conn, kind, ref_id, summary, details, tags, extra):
    """Keep mem_fts in sync with a base-table row (plain table: delete + insert)."""
    if not fts_available(conn):
        return False
    try:
        conn.execute("DELETE FROM mem_fts WHERE kind = ? AND ref_id = ?", (kind, ref_id))
        conn.execute(
            "INSERT INTO mem_fts (kind, ref_id, summary, details, tags, extra) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (kind, ref_id, summary or '', details or '', tags or '', extra or '')
        )
        return True
    except sqlite3.DatabaseError as e:
        print(f"[fts] WARNING: index update failed for {ref_id}: {e}", file=sys.stderr)
        return False


def _fts_rows_for(conn, kind):
    """Yield (ref_id, summary, details, tags, extra) tuples for one kind."""
    tags_col = lambda t: 'tags' if _has_column(conn, t, 'tags') else "''"  # noqa: E731
    if kind == 'steps':
        q = (f"SELECT step_id AS rid, summary, details, {tags_col('steps')} AS tags, "
             f"COALESCE(files_changed, '') AS extra FROM steps")
    elif kind == 'tasks':
        q = (f"SELECT task_id AS rid, summary, '' AS details, {tags_col('tasks')} AS tags, "
             f"COALESCE(status, '') AS extra FROM tasks")
    elif kind == 'decisions':
        q = (f"SELECT decision_id AS rid, summary, COALESCE(rationale, '') AS details, "
             f"{tags_col('decisions')} AS tags, COALESCE(status, '') AS extra FROM decisions")
    elif kind == 'artifacts':
        q = (f"SELECT artifact_id AS rid, COALESCE(description, '') AS summary, "
             f"'' AS details, {tags_col('artifacts')} AS tags, path AS extra FROM artifacts")
    else:
        return []
    return conn.execute(q).fetchall()


def _fts_query_string(query, operator='AND'):
    """Turn free text into a safe FTS5 MATCH expression (quoted terms)."""
    terms = re.findall(r'\w+', query, re.UNICODE)
    terms = [t for t in terms if t]
    if not terms:
        return None
    return f' {operator} '.join(f'"{t}"' for t in terms)


def fts_search(conn, query, limit):
    """Return [(kind, ref_id)] ranked by BM25. AND first, OR fallback for recall."""
    if not fts_available(conn):
        return None
    for op in ('AND', 'OR'):
        expr = _fts_query_string(query, op)
        if not expr:
            return []
        try:
            rows = conn.execute(
                "SELECT kind, ref_id FROM mem_fts WHERE mem_fts MATCH ? "
                "ORDER BY rank LIMIT ?", (expr, limit)
            ).fetchall()
        except sqlite3.DatabaseError as e:
            print(f"[fts] WARNING: query failed ({e}); degrading.", file=sys.stderr)
            return None
        if rows:
            return [(r['kind'], r['ref_id']) for r in rows]
    return []


# ── Embeddings (tier 2) ────────────────────────────────────────────────────

def _pack_vec(vec):
    return struct.pack('<%df' % len(vec), *vec)


def _unpack_vec(blob, dim):
    return struct.unpack('<%df' % dim, blob)


def _cosine(a, b):
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def _http_json(url, payload, timeout):
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url, data=data, headers={'Content-Type': 'application/json'}, method='POST'
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def embed_texts(texts, endpoint, model, timeout=EMBED_TIMEOUT, quiet=False):
    """Embed a list of texts via an Ollama-compatible endpoint. None on any failure."""
    if not texts:
        return []
    url = endpoint.rstrip('/') + '/api/embed'
    try:
        out = _http_json(url, {'model': model, 'input': list(texts)}, timeout)
        vecs = out.get('embeddings')
        if vecs and len(vecs) == len(texts):
            return [list(map(float, v)) for v in vecs]
    except urllib.error.HTTPError as e:
        if e.code != 404:
            if not quiet:
                print(f"[embeddings] {url} failed: HTTP {e.code}", file=sys.stderr)
            return None
    except Exception as e:  # noqa: BLE001 — any transport failure degrades silently
        if not quiet:
            print(f"[embeddings] unreachable ({type(e).__name__}); degrading to tier 1.",
                  file=sys.stderr)
        return None

    # Legacy single-text endpoint
    legacy = endpoint.rstrip('/') + '/api/embeddings'
    vecs = []
    for t in texts:
        try:
            out = _http_json(legacy, {'model': model, 'prompt': t}, timeout)
        except Exception as e:  # noqa: BLE001
            if not quiet:
                print(f"[embeddings] unreachable ({type(e).__name__}); degrading to tier 1.",
                      file=sys.stderr)
            return None
        v = out.get('embedding')
        if not v:
            return None
        vecs.append(list(map(float, v)))
    return vecs


def probe_endpoint(endpoint, model, timeout=PROBE_TIMEOUT):
    """Check reachability, model presence and vector dim. Never raises."""
    result = {'reachable': False, 'model_present': False, 'dim': None,
              'models': [], 'endpoint': endpoint, 'model': model, 'error': None}
    try:
        with urllib.request.urlopen(endpoint.rstrip('/') + '/api/tags', timeout=timeout) as r:
            data = json.loads(r.read().decode('utf-8'))
        result['reachable'] = True
        names = [m.get('name', '') for m in (data.get('models') or [])]
        result['models'] = names
        base = lambda n: n.split(':')[0]  # noqa: E731
        result['model_present'] = any(
            n == model or base(n) == base(model) for n in names
        )
    except Exception as e:  # noqa: BLE001
        result['error'] = f'{type(e).__name__}'
        return result

    if result['model_present']:
        # Reachability should fail fast, but a present local model may need time to
        # cold-start before its first embedding. Keep those two time budgets separate.
        vecs = embed_texts(['probe'], endpoint, model,
                           timeout=EMBED_TIMEOUT, quiet=True)
        if vecs:
            result['dim'] = len(vecs[0])
        else:
            result['model_present'] = False
            result['error'] = 'model present but embed call failed'
    return result


def _probe_sidecar(db_path):
    return db_path + '.probe.json'


def probe_cache_get(conn, db_path, max_age=PROBE_CACHE_SECONDS):
    """Return a cached probe result if fresh, else None.

    Cached in two places: `meta.embed_probe` (per spec, portable with the DB) and a
    sidecar JSON next to the DB. The sidecar exists because read-only commands never
    write the DB back — without it, read commands would re-probe every single call.
    """
    candidates = []
    try:
        with open(_probe_sidecar(db_path)) as f:
            candidates.append(json.load(f))
    except (OSError, ValueError):
        pass
    raw = _get_meta(conn, 'embed_probe')
    if raw:
        try:
            candidates.append(json.loads(raw))
        except ValueError:
            pass
    best = None
    for c in candidates:
        if not isinstance(c, dict):
            continue
        ts = c.get('_cached_ts', 0)
        if best is None or ts > best.get('_cached_ts', 0):
            best = c
    if not best:
        return None
    if time.time() - best.get('_cached_ts', 0) > max_age:
        return None
    return best


def probe_cache_set(conn, db_path, result):
    result = dict(result)
    result['_cached_ts'] = time.time()
    result['_cached_utc'] = utc_now()
    try:
        with open(_probe_sidecar(db_path), 'w') as f:
            json.dump(result, f)
    except OSError:
        pass
    try:
        _set_meta(conn, 'embed_probe', json.dumps(result))
    except sqlite3.DatabaseError:
        pass
    return result


def embed_ready(conn, db_path, cfg, allow_probe=True):
    """Resolve tier-2 availability, using the 15-minute probe cache."""
    if cfg['mode'] == 'off':
        return False, {'reachable': False, 'model_present': False, 'error': 'mode=off'}
    cached = probe_cache_get(conn, db_path)
    if cached is None and allow_probe:
        cached = probe_cache_set(conn, db_path, probe_endpoint(cfg['endpoint'], cfg['model']))
    if cached is None:
        return False, {'reachable': False, 'model_present': False, 'error': 'not probed'}
    ok = bool(cached.get('reachable') and cached.get('model_present'))
    return ok, cached


def _embed_text_for(kind, summary, details, tags):
    parts = [p for p in (summary, details, tags) if p]
    return '\n'.join(parts)[:8000]


def store_vector(conn, kind, ref_id, model, vec):
    dim = len(vec)
    conn.execute("""
        INSERT INTO embeddings (kind, ref_id, model, dim, vec, updated_ts)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(kind, ref_id, model) DO UPDATE SET
          dim = excluded.dim, vec = excluded.vec, updated_ts = excluded.updated_ts
    """, (kind, ref_id, model, dim, sqlite3.Binary(_pack_vec(vec)), utc_now()))


def maybe_embed(conn, db_path, db_dir, kind, ref_id, summary, details, tags):
    """Best-effort embed on write. MUST NOT block or fail the write."""
    cfg = embed_config(db_dir)
    if cfg['mode'] == 'off':
        return False
    if not _has_table(conn, 'embeddings'):
        return False
    ok, info = embed_ready(conn, db_path, cfg)
    if not ok:
        if cfg['mode'] == 'required':
            print(f"[embeddings] ERROR: mode=required but endpoint {cfg['endpoint']} "
                  f"is not usable ({info.get('error') or 'model missing'}). The write "
                  f"succeeded; the vector was NOT stored. Fix the endpoint or set "
                  f"embeddings.mode to auto/off.", file=sys.stderr)
        return False
    text = _embed_text_for(kind, summary, details, tags)
    if not text.strip():
        return False
    vecs = embed_texts([text], cfg['endpoint'], cfg['model'])
    if not vecs:
        if cfg['mode'] == 'required':
            print("[embeddings] ERROR: mode=required but the embed call failed. "
                  "The write succeeded; the vector was NOT stored.", file=sys.stderr)
        return False
    store_vector(conn, kind, ref_id, cfg['model'], vecs[0])
    return True


def vector_search(conn, db_path, db_dir, query, limit, ferried=None):
    """Brute-force cosine over stored vectors. Returns [(kind, ref_id)] or None.

    `ferried` is a parsed ferry payload carrying a pre-computed query vector — the
    escape hatch for sandboxed agents that cannot reach the embedding endpoint
    themselves (see the MCP bridge). When present, no network call is made.
    """
    cfg = embed_config(db_dir)
    if not _has_table(conn, 'embeddings'):
        return None

    if ferried is not None:
        model = ferried.get('model') or cfg['model']
        q = ferried['query']
    else:
        if cfg['mode'] == 'off':
            return None
        model = cfg['model']
        ok, info = embed_ready(conn, db_path, cfg)
        if not ok:
            if cfg['mode'] == 'required':
                print(f"[embeddings] ERROR: mode=required but endpoint {cfg['endpoint']} "
                      f"is not usable ({info.get('error') or 'model missing'}).",
                      file=sys.stderr)
                sys.exit(4)
            return None

    rows = conn.execute(
        "SELECT kind, ref_id, dim, vec FROM embeddings WHERE model = ?", (model,)
    ).fetchall()
    if not rows:
        return []

    if ferried is None:
        qv = embed_texts([query], cfg['endpoint'], model)
        if not qv:
            if cfg['mode'] == 'required':
                print("[embeddings] ERROR: mode=required but the query embed call failed.",
                      file=sys.stderr)
                sys.exit(4)
            return None
        q = qv[0]
    scored = []
    for r in rows:
        try:
            v = _unpack_vec(r['vec'], r['dim'])
        except (struct.error, TypeError):
            continue
        if len(v) != len(q):
            continue
        c = _cosine(q, v)
        if c >= cfg['vector_min_cos']:
            scored.append((c, r['kind'], r['ref_id']))
    scored.sort(reverse=True)
    return [(k, rid) for _, k, rid in scored[:limit]]


# ── Ferry protocol (sandboxed agents; see mcp-bridge/) ─────────────────────
#
# A sandboxed agent's shell usually cannot reach the host's embedding endpoint, but a
# local MCP server can. The ferry moves vectors across that boundary through a plain
# JSON file in the project folder:
#
#   1. memory_db.py pending_vectors      -> what needs embedding, and the exact text
#   2. MCP tool embed_texts(...)         -> vectors (runs on the host)
#   3. memory_db.py store_vectors        -> vectors land in the DB
#
# Ferry file shape (both keys optional; `items` for storage, `query` for search):
#   {"model": "qwen3-embedding:0.6b", "dim": 1024,
#    "items": [{"kind": "steps", "ref_id": "STEP-0042", "vector": [...]}],
#    "query": [...]}

FERRY_DEFAULT = '.embed_ferry.json'


def read_ferry(path):
    """Load and structurally validate a ferry file. Exits 6 on any problem."""
    try:
        with open(path) as f:
            payload = json.load(f)
    except OSError as e:
        print(f"[ferry] Cannot read {path}: {e}", file=sys.stderr)
        sys.exit(6)
    except ValueError as e:
        print(f"[ferry] {path} is not valid JSON: {e}", file=sys.stderr)
        sys.exit(6)
    if not isinstance(payload, dict):
        print(f"[ferry] {path} must contain a JSON object.", file=sys.stderr)
        sys.exit(6)

    model = (payload.get('model') or '').strip()
    if not model:
        print(f"[ferry] {path} is missing a non-empty \"model\".", file=sys.stderr)
        sys.exit(6)

    dim = payload.get('dim')
    if dim is not None:
        try:
            dim = int(dim)
        except (TypeError, ValueError):
            print(f"[ferry] {path}: \"dim\" must be an integer.", file=sys.stderr)
            sys.exit(6)

    def _vec(v, label):
        if not isinstance(v, list) or not v:
            print(f"[ferry] {path}: {label} must be a non-empty list of numbers.",
                  file=sys.stderr)
            sys.exit(6)
        try:
            out = [float(x) for x in v]
        except (TypeError, ValueError):
            print(f"[ferry] {path}: {label} contains a non-numeric value.",
                  file=sys.stderr)
            sys.exit(6)
        if dim is not None and len(out) != dim:
            print(f"[ferry] {path}: {label} has {len(out)} values but dim says {dim}.",
                  file=sys.stderr)
            sys.exit(6)
        return out

    items = []
    for i, raw in enumerate(payload.get('items') or []):
        if not isinstance(raw, dict):
            print(f"[ferry] {path}: items[{i}] must be an object.", file=sys.stderr)
            sys.exit(6)
        kind, ref_id = raw.get('kind'), raw.get('ref_id')
        if kind not in FTS_KINDS:
            print(f"[ferry] {path}: items[{i}].kind must be one of "
                  f"{', '.join(FTS_KINDS)} (got {kind!r}).", file=sys.stderr)
            sys.exit(6)
        if not ref_id or not isinstance(ref_id, str):
            print(f"[ferry] {path}: items[{i}].ref_id must be a non-empty string.",
                  file=sys.stderr)
            sys.exit(6)
        items.append({'kind': kind, 'ref_id': ref_id,
                      'vector': _vec(raw.get('vector'), f'items[{i}].vector')})

    query = _vec(payload['query'], 'query') if payload.get('query') is not None else None

    if not items and query is None:
        print(f"[ferry] {path} carries neither \"items\" nor \"query\".", file=sys.stderr)
        sys.exit(6)

    lengths = {len(it['vector']) for it in items} | ({len(query)} if query else set())
    if len(lengths) > 1:
        print(f"[ferry] {path}: mixed vector lengths {sorted(lengths)} — one ferry file "
              f"must carry one model's vectors only.", file=sys.stderr)
        sys.exit(6)

    return {'model': model, 'dim': dim or (lengths.pop() if lengths else None),
            'items': items, 'query': query}


def rrf_merge(ranked_lists, k=RRF_K):
    """Reciprocal Rank Fusion: score = sum(1 / (k + rank)), rank starting at 1."""
    scores, first_seen = {}, {}
    for lst in ranked_lists:
        if not lst:
            continue
        for i, key in enumerate(lst):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + i + 1)
            first_seen.setdefault(key, len(first_seen))
    return [key for key, _ in sorted(
        scores.items(), key=lambda kv: (-kv[1], first_seen[kv[0]])
    )]


# ── File tracking helpers (powers human-edit / drift detection) ────────────

def _hash_file(path):
    """Short sha256 of a file, or None if unreadable/not a file."""
    if not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    try:
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                h.update(chunk)
        return h.hexdigest()[:16]
    except OSError:
        return None


_MEMORY_PROJECTION_NAMES = frozenset({
    'INDEX.md', 'TASKS.md', 'DECISIONS.md', 'CHANGELOG.md', 'CURRENT.md',
})


def _is_memory_projection(path, db_path):
    """True only for DB-derived markdown files at the project_memory root."""
    memory_dir = os.path.realpath(os.path.dirname(db_path))
    project_root = os.path.dirname(memory_dir)
    candidates = {os.path.realpath(path)}
    if not os.path.isabs(path):
        candidates.add(os.path.realpath(os.path.join(project_root, path)))
        candidates.add(os.path.realpath(os.path.join(memory_dir, path)))
    return any(
        candidate == os.path.join(memory_dir, name)
        for candidate in candidates
        for name in _MEMORY_PROJECTION_NAMES
    )


def _purge_projection_tracking(conn, db_path):
    """Remove legacy tracking rows for generated memory projections."""
    removed = 0
    rows = conn.execute("SELECT path FROM files").fetchall()
    for row in rows:
        if _is_memory_projection(row['path'], db_path):
            cur = conn.execute("DELETE FROM files WHERE path = ?", (row['path'],))
            removed += max(cur.rowcount, 0)
    return removed


def _track_files(conn, files_csv, db_path):
    """Record current hashes, while excluding DB-derived memory projections."""
    tracked = 0
    untracked = 0
    ignored = 0
    _purge_projection_tracking(conn, db_path)
    for raw in files_csv.split(','):
        p = raw.strip()
        if not p:
            continue
        if _is_memory_projection(p, db_path):
            ignored += 1
            continue
        hv = _hash_file(p)
        if hv is None:
            cur = conn.execute("DELETE FROM files WHERE path = ?", (p,))
            untracked += max(cur.rowcount, 0)
            continue
        conn.execute("""
            INSERT INTO files (path, last_hash, last_seen_ts) VALUES (?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
              last_hash = excluded.last_hash, last_seen_ts = excluded.last_seen_ts
        """, (p, hv, utc_now()))
        tracked += 1
    return tracked, untracked, ignored


def _file_drift(conn, db_path):
    """Compare monitored hashes with reality. Generated projections are excluded."""
    changed, missing = [], []
    for r in conn.execute("SELECT path, last_hash FROM files").fetchall():
        if _is_memory_projection(r['path'], db_path):
            continue
        hv = _hash_file(r['path'])
        if hv is None:
            missing.append(r['path'])
        elif r['last_hash'] and hv != r['last_hash']:
            changed.append(r['path'])
    return changed, missing


# ── Continuity payloads, workspace reconciliation and projections ─────────

CHECKPOINT_REQUIRED_FIELDS = (
    'objective', 'current_subtask', 'exact_next_action', 'last_completed',
    'user_constraints', 'working_files', 'evidence', 'provisional_hypotheses',
    'open_questions', 'active_task_ids', 'relevant_decision_ids',
)

CHECKPOINT_REQUIRED_LIST_FIELDS = (
    'user_constraints', 'working_files', 'evidence', 'provisional_hypotheses',
    'open_questions', 'active_task_ids', 'relevant_decision_ids',
)

CHECKPOINT_OPTIONAL_LIST_FIELDS = ('test_state', 'active_subagents', 'notes')


def _full_hash_file(path):
    if not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    try:
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _project_root(db_path):
    return os.path.dirname(os.path.dirname(os.path.abspath(db_path)))


def _safe_project_file(db_path, raw_path):
    root = os.path.realpath(_project_root(db_path))
    if not raw_path:
        return None, None
    candidate = str(raw_path)
    absolute = (os.path.realpath(candidate) if os.path.isabs(candidate)
                else os.path.realpath(os.path.join(root, candidate)))
    try:
        if os.path.commonpath([root, absolute]) != root:
            return None, None
    except ValueError:
        return None, None
    display = os.path.relpath(absolute, root)
    return absolute, display


def _run_git(root, *argv):
    try:
        p = subprocess.run(
            ['git', '-C', root, *argv], capture_output=True, text=True,
            timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return redact_text(p.stdout.strip())


def workspace_snapshot(db_path, working_files=None):
    root = _project_root(db_path)
    branch = _run_git(root, 'branch', '--show-current')
    head = _run_git(root, 'rev-parse', 'HEAD')
    status = _run_git(root, 'status', '--porcelain=v1', '--untracked-files=all')
    dirty = []
    if status:
        for line in status.splitlines()[:200]:
            dirty.append(redact_text(line[3:] if len(line) > 3 else line))
    files = []
    for item in working_files or []:
        raw = item.get('path') if isinstance(item, dict) else item
        absolute, display = _safe_project_file(db_path, raw)
        entry = dict(item) if isinstance(item, dict) else {'path': str(raw)}
        if absolute is None:
            entry['workspace_state'] = 'outside-project-or-invalid'
            entry['checkpoint_sha256'] = None
        else:
            entry['path'] = display
            entry['workspace_state'] = 'present' if os.path.isfile(absolute) else 'missing'
            entry['checkpoint_sha256'] = _full_hash_file(absolute)
        files.append(redact_value(entry))
    return {
        'project_root_sha256': hashlib.sha256(os.path.realpath(root).encode()).hexdigest(),
        'git_branch': branch,
        'git_head': head,
        'git_dirty_paths': dirty,
        'working_files': files,
    }


def _normalize_checkpoint_collections(payload):
    """Return a copy whose checkpoint collection fields are always valid lists."""
    clean = dict(payload)
    for key in CHECKPOINT_REQUIRED_LIST_FIELDS:
        if not isinstance(clean.get(key), list):
            raise ValueError(f'checkpoint.{key} must be a list')
    for key in CHECKPOINT_OPTIONAL_LIST_FIELDS:
        value = clean.get(key)
        if value is None or value == '':
            clean[key] = []
        elif isinstance(value, str):
            clean[key] = [value] if value.strip() else []
        elif isinstance(value, list):
            clean[key] = value
        else:
            raise ValueError(
                f'checkpoint.{key} must be a list, a non-empty string, null, or omitted'
            )
    return clean


def _checkpoint_items(payload, key):
    """Defensive renderer path: a declared checkpoint collection is always a list."""
    normalized = _normalize_checkpoint_collections(payload)
    value = normalized.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f'checkpoint.{key} must be a list')
    return value


def _validate_checkpoint_payload(payload, db_path):
    if not isinstance(payload, dict):
        raise ValueError('checkpoint payload must be a JSON object')
    missing = [key for key in CHECKPOINT_REQUIRED_FIELDS if key not in payload]
    if missing:
        raise ValueError('checkpoint is missing required field(s): ' + ', '.join(missing))
    for key in ('objective', 'current_subtask', 'exact_next_action', 'last_completed'):
        if not isinstance(payload.get(key), str) or not payload[key].strip():
            raise ValueError(f'checkpoint.{key} must be a non-empty string')
    clean = _normalize_checkpoint_collections(redact_value(dict(payload)))
    clean['payload_version'] = int(clean.get('payload_version') or 1)
    clean['_workspace'] = workspace_snapshot(db_path, clean.get('working_files'))
    clean['working_files'] = clean['_workspace']['working_files']
    return clean


def _clip(value, limit):
    text = redact_text(value or '').strip()
    if len(text) <= limit:
        return text
    return text[:max(0, limit - 1)].rstrip() + '…'


def _bounded_items(items, count, chars=300):
    out = []
    for item in (items or [])[:count]:
        if isinstance(item, dict):
            out.append(_clip(canonical_json(redact_value(item)), chars))
        else:
            out.append(_clip(item, chars))
    return out


def _marker_paths(db_path, host_session_key):
    base = os.path.join(_continuity_runtime_dir(db_path), 'sessions',
                        _safe_key(host_session_key))
    _ensure_private_dir(base)
    return os.path.join(base, 'resume_required.json'), os.path.join(base, 'current.json')


def _write_resume_marker(db_path, host_session_key, agent_id, checkpoint_id,
                         generation, required, reason):
    marker_path, _ = _marker_paths(db_path, host_session_key)
    atomic_write_json(marker_path, {
        'required': bool(required),
        'host_session_key': host_session_key,
        'agent_id': agent_id,
        'checkpoint_id': checkpoint_id,
        'generation': int(generation or 0),
        'reason': reason,
        'updated_ts': utc_now(),
    })
    return marker_path


def _current_projection_text(payload, host_session_key, agent_id, checkpoint_id,
                             generation, resume_required, last_step, cfg,
                             checkpoint_status='active'):
    files = _checkpoint_items(payload, 'working_files')
    evidence = (_checkpoint_items(payload, 'evidence') +
                _checkpoint_items(payload, 'test_state'))
    provisional = _checkpoint_items(payload, 'provisional_hypotheses')
    constraints = _checkpoint_items(payload, 'user_constraints')
    lines = [
        f'<!-- GENERATED: do not hand-edit. checkpoint: {checkpoint_id} -->',
        '# Current Continuity State', '',
        f'- host_session: {host_session_key}',
        f'- agent: {agent_id}',
        f'- generation: {int(generation or 0)}',
        f'- checkpoint: {checkpoint_id}',
        f'- checkpoint_status: {checkpoint_status}',
        f'- resume_required: {str(bool(resume_required)).lower()}',
        f'- last_durable_step: {last_step or "none"}', '',
        '## Objective', _clip(payload.get('objective'), 700), '',
        '## Current Subtask', _clip(payload.get('current_subtask'), 550), '',
        '## Exact Next Action', _clip(payload.get('exact_next_action'), 900), '',
        '## Working Files',
    ]
    for item in files[:4]:
        if isinstance(item, dict):
            symbols = ', '.join(map(str, item.get('symbols') or [])) or 'no symbols named'
            state = item.get('state') or item.get('workspace_state') or 'unknown'
            lines.append(f"- `{_clip(item.get('path'), 240)}` :: {_clip(symbols, 180)} :: "
                         f"{_clip(state, 180)}")
        else:
            lines.append(f'- `{_clip(item, 300)}`')
    lines += ['', '## Evidence and Test State']
    lines += [f'- {x}' for x in _bounded_items(evidence, 4, 420)] or ['- none recorded']
    lines += ['', '## Provisional, Not Durable']
    lines += [f'- {x}' for x in _bounded_items(provisional, 2, 420)] or ['- none recorded']
    lines += ['', '## User Constraints']
    lines += [f'- {x}' for x in _bounded_items(constraints, 4, 360)] or ['- none recorded']
    lines += ['', '## Memory Pointers',
              '- tasks: ' + (', '.join(map(str, _checkpoint_items(
                  payload, 'active_task_ids'))) or 'none'),
              '- decisions: ' + (', '.join(map(str, _checkpoint_items(
                  payload, 'relevant_decision_ids'))) or 'none')]

    max_lines = cfg['current_max_lines']
    max_chars = cfg['current_max_chars']
    text = '\n'.join(lines).rstrip() + '\n'
    if len(lines) > max_lines or len(text) > max_chars:
        file_text = '; '.join(
            str(item.get('path')) if isinstance(item, dict) else str(item)
            for item in files[:8]
        ) or 'none recorded'
        values = {
            'objective': str(payload.get('objective') or 'none recorded'),
            'current': str(payload.get('current_subtask') or 'none recorded'),
            'next': str(payload.get('exact_next_action') or 'none recorded'),
            'files': file_text,
            'evidence': '; '.join(_bounded_items(evidence, 6, 280)) or 'none recorded',
            'provisional': '; '.join(_bounded_items(provisional, 4, 280)) or 'none recorded',
            'constraints': '; '.join(_bounded_items(constraints, 6, 280)) or 'none recorded',
            'pointers': ('tasks=' +
                         (', '.join(map(str, _checkpoint_items(
                             payload, 'active_task_ids'))) or 'none') +
                         '; decisions=' +
                         (', '.join(map(str, _checkpoint_items(
                             payload, 'relevant_decision_ids'))) or 'none')),
        }
        limits = {
            'objective': 500, 'current': 320, 'next': 700, 'files': 600,
            'evidence': 620, 'provisional': 380, 'constraints': 560,
            'pointers': 440,
        }
        minimums = {
            'objective': 64, 'current': 48, 'next': 80, 'files': 32,
            'evidence': 32, 'provisional': 32, 'constraints': 64, 'pointers': 48,
        }

        def render_compact_current():
            compact = [
                f'<!-- GENERATED: do not hand-edit. checkpoint: {checkpoint_id} -->',
                '# Current Continuity State',
                f'- host_session: {host_session_key}',
                f'- agent: {agent_id}',
                f'- generation: {int(generation or 0)}',
                f'- checkpoint: {checkpoint_id}',
                f'- checkpoint_status: {checkpoint_status}',
                f'- resume_required: {str(bool(resume_required)).lower()}',
                f'- last_durable_step: {last_step or "none"}',
                '## Objective', _clip(values['objective'], limits['objective']),
                '## Current Subtask', _clip(values['current'], limits['current']),
                '## Exact Next Action', _clip(values['next'], limits['next']),
                '## Working Files', '- ' + _clip(values['files'], limits['files']),
                '## Evidence and Test State', '- ' + _clip(values['evidence'], limits['evidence']),
                '## Provisional, Not Durable', '- ' + _clip(values['provisional'], limits['provisional']),
                '## User Constraints', '- ' + _clip(values['constraints'], limits['constraints']),
                '## Memory Pointers', '- ' + _clip(values['pointers'], limits['pointers']),
            ]
            return '\n'.join(compact).rstrip() + '\n'

        text = render_compact_current()
        while len(text) > max_chars:
            candidates = [key for key in limits if limits[key] > minimums[key]]
            if not candidates:
                break
            key = max(candidates, key=lambda item: limits[item] - minimums[item])
            limits[key] = max(minimums[key], limits[key] - max(16, len(text) - max_chars))
            text = render_compact_current()
        if len(text) > max_chars:
            text = text[:max(0, max_chars - 2)].rstrip() + '…\n'
    return text


def _write_checkpoint_projections(db_path, cconn, payload, host_session_key,
                                  agent_id, checkpoint_id, generation,
                                  resume_required, last_step, cfg,
                                  checkpoint_status='active'):
    marker_path, current_json_path = _marker_paths(db_path, host_session_key)
    projection = _current_projection_text(
        payload, host_session_key, agent_id, checkpoint_id, generation,
        resume_required, last_step, cfg, checkpoint_status
    )
    current_payload = {
        'payload_version': 1,
        'host_session_key': host_session_key,
        'agent_id': agent_id,
        'generation': int(generation or 0),
        'checkpoint_id': checkpoint_id,
        'checkpoint_status': checkpoint_status,
        'resume_required': bool(resume_required),
        'last_durable_step_id': last_step,
        'payload_sha256': payload_hash(payload),
        'updated_ts': utc_now(),
    }
    atomic_write_json(current_json_path, current_payload)
    _write_resume_marker(db_path, host_session_key, agent_id, checkpoint_id,
                         generation, resume_required,
                         'checkpoint' if not resume_required else 'resume_pending')
    if agent_id == 'root':
        current_path = os.path.join(os.path.dirname(db_path), 'CURRENT.md')
        atomic_write_text(current_path, projection)
        _cmeta_set(cconn, 'current_checkpoint_id', checkpoint_id)
        _cmeta_set(cconn, 'current_sha256', hashlib.sha256(
            projection.encode('utf-8')).hexdigest())
    else:
        agent_path = os.path.join(_continuity_runtime_dir(db_path), 'agents',
                                  _safe_key(host_session_key + ':' + agent_id) + '.md')
        atomic_write_text(agent_path, projection)
    return marker_path


_BOOT_CONTRACT = """## Critical Continuity Contract (v6)

1. **Chat is disposable.** Durable history lives in `memory.sqlite`; unfinished intent lives in the continuity store.
2. **Recover before work.** When `resume_required` is set, run `resume` before reading broadly, editing, or calling project tools.
3. **Checkpoint the gap.** Never exceed five tool calls without a durable save or semantic checkpoint.
4. **Save before pressure.** Checkpoint before large outputs, broad searches, subagents, model changes, and risky operations.
5. **Do not promote guesses.** Hypotheses and compact summaries are provisional until explicitly validated and promoted.
6. **Workspace wins.** Reconcile the checkpoint against the current files and Git state before continuing.
"""


def ensure_boot_continuity_contract(db_dir):
    path = os.path.join(db_dir, 'BOOT.md')
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read()
    except OSError:
        text = '# Project Memory Boot Rules\n\n'
    if '## Critical Continuity Contract (v6)' in text:
        return False
    lines = text.splitlines()
    if lines and lines[0].startswith('#'):
        updated = lines[0] + '\n\n' + _BOOT_CONTRACT + '\n' + '\n'.join(lines[1:]).lstrip()
    else:
        updated = '# Project Memory Boot Rules\n\n' + _BOOT_CONTRACT + '\n' + text
    atomic_write_text(path, updated.rstrip() + '\n')
    return True


def _initial_current_text(last_step):
    return (
        '<!-- GENERATED: do not hand-edit. checkpoint: none -->\n'
        '# Current Continuity State\n\n'
        '- host_session: none\n'
        '- agent: root\n'
        '- generation: 0\n'
        '- checkpoint: none\n'
        '- checkpoint_status: none\n'
        '- resume_required: false\n'
        f'- last_durable_step: {last_step or "none"}\n\n'
        '## Status\n'
        'No active semantic checkpoint. Durable history remains available through '
        '`memory.sqlite` and `INDEX.md`.\n'
    )


def _checkpoint_payload_from_row(row):
    try:
        payload = json.loads(row['payload_json'])
    except (TypeError, ValueError) as e:
        raise ValueError(f"checkpoint {row['checkpoint_id']} has invalid JSON") from e
    if payload_hash(payload) != row['payload_sha256']:
        raise ValueError(f"checkpoint {row['checkpoint_id']} checksum mismatch")
    try:
        return _normalize_checkpoint_collections(redact_value(payload))
    except ValueError as e:
        raise ValueError(f"checkpoint {row['checkpoint_id']} invalid: {e}") from e


def _fallback_checkpoint_payload(state):
    return _normalize_checkpoint_collections({
        'objective': 'Recover the active project from durable memory and workspace state.',
        'current_subtask': 'Semantic checkpoint missing.',
        'exact_next_action': (
            'Inspect the last durable step and current workspace before continuing.'
        ),
        'last_completed': state['last_durable_step_id'] or 'none',
        'user_constraints': [], 'working_files': [], 'evidence': [],
        'provisional_hypotheses': [], 'open_questions': [],
        'active_task_ids': [], 'relevant_decision_ids': [],
    })


def refresh_agent_projections(durable_conn, continuity_conn, db_path,
                              host_session_key, agent_id, cfg):
    """Regenerate every projection from committed continuity and durable state."""
    state = continuity_conn.execute(
        'SELECT * FROM agent_state WHERE host_session_key = ? AND agent_id = ?',
        (host_session_key, agent_id)
    ).fetchone()
    if not state:
        raise ValueError(
            f'agent state not found for {host_session_key}:{agent_id}'
        )
    checkpoint = None
    if state['last_checkpoint_id']:
        checkpoint = continuity_conn.execute(
            'SELECT * FROM checkpoints WHERE checkpoint_id = ?',
            (state['last_checkpoint_id'],)
        ).fetchone()
    payload = (_checkpoint_payload_from_row(checkpoint) if checkpoint
               else _fallback_checkpoint_payload(state))
    checkpoint_id = checkpoint['checkpoint_id'] if checkpoint else None
    checkpoint_status = checkpoint['status'] if checkpoint else 'missing'
    last_step = state['last_durable_step_id'] or _last_step_id(durable_conn)
    return _write_checkpoint_projections(
        db_path, continuity_conn, payload, host_session_key, agent_id,
        checkpoint_id, state['compaction_generation'],
        bool(state['resume_required']), last_step, cfg, checkpoint_status
    )


def _refresh_agent_projections_warn(durable_conn, continuity_conn, db_path,
                                    host_session_key, agent_id, cfg):
    try:
        refresh_agent_projections(
            durable_conn, continuity_conn, db_path, host_session_key, agent_id, cfg
        )
        return True
    except (OSError, ValueError, sqlite3.DatabaseError) as e:
        print(
            '[continuity projection] WARNING: SQLite state was saved but generated '
            f'projections could not be synchronized: {e}. Run refresh_projections '
            'for the affected host session.', file=sys.stderr
        )
        return False


def reconcile_checkpoint(db_path, payload):
    old = payload.get('_workspace') or {}
    current = workspace_snapshot(db_path, payload.get('working_files'))
    changed, missing, outside = [], [], []
    previous_files = {
        str(item.get('path')): item for item in (old.get('working_files') or [])
        if isinstance(item, dict)
    }
    for item in current.get('working_files') or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get('path'))
        before = previous_files.get(path) or {}
        if item.get('workspace_state') == 'outside-project-or-invalid':
            outside.append(path)
        elif item.get('workspace_state') == 'missing':
            missing.append(path)
        elif before.get('checkpoint_sha256') != item.get('checkpoint_sha256'):
            changed.append(path)
    git_changes = []
    if old.get('git_branch') and current.get('git_branch') != old.get('git_branch'):
        git_changes.append(
            f"branch {old.get('git_branch')} -> {current.get('git_branch') or 'unknown'}"
        )
    if old.get('git_head') and current.get('git_head') != old.get('git_head'):
        git_changes.append(
            f"HEAD {str(old.get('git_head'))[:12]} -> "
            f"{str(current.get('git_head') or 'unknown')[:12]}"
        )
    return {
        'required': bool(changed or missing or outside or git_changes),
        'changed_files': changed,
        'missing_files': missing,
        'invalid_files': outside,
        'git_changes': git_changes,
        'current': current,
    }


def _resume_capsule(payload, checkpoint_id, generation, last_step,
                    resume_required, reconciliation, max_chars, semantic_missing=False):
    authority = ('workspace + durable memory override host compact summary; '
                 'continuity is provisional until reconciled')
    action = _clip(payload.get('exact_next_action'), 900)
    if reconciliation.get('required'):
        problems = (reconciliation.get('changed_files', []) +
                    reconciliation.get('missing_files', []) +
                    reconciliation.get('invalid_files', []) +
                    reconciliation.get('git_changes', []))
        action = ('Reconcile the checkpoint against the changed workspace first: ' +
                  '; '.join(problems[:8]))
    lines = [
        '[Project Memory Continuity Capsule]',
        f'checkpoint: {checkpoint_id or "none"}',
        f'generation: {int(generation or 0)}',
        f'authority: {authority}',
        f'resume_required: {str(bool(resume_required)).lower()}', '',
        'Objective:', _clip(payload.get('objective') or 'Recover from durable project state.', 700), '',
        'Current subtask:', _clip(payload.get('current_subtask') or 'No semantic checkpoint is available.', 550), '',
        'Last durable step:', str(last_step or 'none'), '',
        'Exact next action:', _clip(action, 1000), '',
    ]
    if semantic_missing:
        lines += ['WARNING:', 'semantic checkpoint missing; do not fabricate lost reasoning.', '']
    lines += ['Working files:']
    for item in _checkpoint_items(payload, 'working_files')[:5]:
        if isinstance(item, dict):
            symbols = ', '.join(map(str, item.get('symbols') or [])) or 'no symbols named'
            lines.append(f"- {_clip(item.get('path'), 240)} :: {_clip(symbols, 180)} :: "
                         f"{_clip(item.get('state') or item.get('workspace_state') or 'unknown', 180)}")
        else:
            lines.append(f'- {_clip(item, 350)}')
    lines += ['', 'Evidence:']
    lines += [f'- {x}' for x in _bounded_items(
        _checkpoint_items(payload, 'evidence') +
        _checkpoint_items(payload, 'test_state'),
        5, 360
    )] or ['- none recorded']
    lines += ['', 'Provisional, not durable:']
    lines += [f'- {x}' for x in _bounded_items(
        _checkpoint_items(payload, 'provisional_hypotheses'), 3, 360
    )] or ['- none recorded']
    lines += ['', 'User constraints:']
    lines += [f'- {x}' for x in _bounded_items(
        _checkpoint_items(payload, 'user_constraints'), 5, 320)] \
             or ['- none recorded']
    lines += ['', 'Pointers:',
              'tasks: ' + (', '.join(map(str, _checkpoint_items(
                  payload, 'active_task_ids'))) or 'none'),
              'decisions: ' + (', '.join(map(str, _checkpoint_items(
                  payload, 'relevant_decision_ids'))) or 'none')]
    subagents = _checkpoint_items(payload, 'active_subagents')
    lines.append('active_subagents: ' + (', '.join(map(str, subagents[:10])) or 'none'))
    if reconciliation.get('required'):
        lines += ['', 'RECONCILIATION REQUIRED']
        for label, values in (
            ('changed', reconciliation.get('changed_files')),
            ('missing', reconciliation.get('missing_files')),
            ('invalid', reconciliation.get('invalid_files')),
            ('git', reconciliation.get('git_changes')),
        ):
            if values:
                lines.append(f'- {label}: ' + ', '.join(map(str, values[:10])))
    else:
        lines += ['', 'Recovery check:',
                  'No checkpointed-file or Git pointer drift detected. Continue with the exact next action.']
    text = '\n'.join(lines).rstrip() + '\n'
    if len(text) > max_chars:
        # A compact capsule still retains every recovery-critical category. Do not
        # blindly tail-clip: constraints and durable pointers are as authoritative as
        # the objective and exact next action during post-compaction recovery.
        constraints = '; '.join(_bounded_items(
            _checkpoint_items(payload, 'user_constraints'), 5, 240
        )) or 'none recorded'
        tasks = ', '.join(map(str, _checkpoint_items(
            payload, 'active_task_ids'))) or 'none'
        decisions = ', '.join(map(str, _checkpoint_items(
            payload, 'relevant_decision_ids'))) or 'none'
        subagents = ', '.join(map(str, _checkpoint_items(
            payload, 'active_subagents')[:10])) or 'none'
        pointer_text = f'tasks={tasks}; decisions={decisions}; subagents={subagents}'
        reconcile_text = 'none'
        if reconciliation.get('required'):
            problems = (reconciliation.get('changed_files', []) +
                        reconciliation.get('missing_files', []) +
                        reconciliation.get('invalid_files', []) +
                        reconciliation.get('git_changes', []))
            reconcile_text = '; '.join(map(str, problems[:8])) or 'required'
        warning = ('semantic checkpoint missing; do not fabricate lost reasoning'
                   if semantic_missing else 'none')
        values = {
            'objective': str(payload.get('objective') or
                             'Recover from durable project state.'),
            'current': str(payload.get('current_subtask') or
                           'No semantic checkpoint is available.'),
            'next': str(action or 'Inspect durable memory and the workspace.'),
            'constraints': constraints,
            'pointers': pointer_text,
            'reconciliation': reconcile_text,
        }
        limits = {
            'objective': 520, 'current': 320, 'next': 680,
            'constraints': 520, 'pointers': 420, 'reconciliation': 420,
        }
        minimums = {
            'objective': 48, 'current': 32, 'next': 48,
            'constraints': 32, 'pointers': 32, 'reconciliation': 16,
        }

        def render_compact():
            compact_lines = [
                '[Project Memory Continuity Capsule - compact]',
                f'checkpoint: {checkpoint_id or "none"}',
                f'generation: {int(generation or 0)}',
                f'authority: {authority}',
                f'resume_required: {str(bool(resume_required)).lower()}',
                f'warning: {warning}',
                f'objective: {_clip(values["objective"], limits["objective"])}',
                f'current: {_clip(values["current"], limits["current"])}',
                f'last durable step: {last_step or "none"}',
                f'exact next action: {_clip(values["next"], limits["next"])}',
                f'user constraints: {_clip(values["constraints"], limits["constraints"])}',
                f'durable pointers: {_clip(values["pointers"], limits["pointers"])}',
                f'reconciliation: {_clip(values["reconciliation"], limits["reconciliation"])}',
            ]
            return '\n'.join(compact_lines).rstrip() + '\n'

        text = render_compact()
        # Reduce the largest flexible field first while keeping every labelled field.
        while len(text) > max_chars:
            candidates = [
                key for key in limits if limits[key] > minimums[key]
            ]
            if not candidates:
                break
            key = max(candidates, key=lambda item: limits[item] - minimums[item])
            limits[key] = max(minimums[key], limits[key] - max(16, len(text) - max_chars))
            text = render_compact()
        if len(text) > max_chars:
            # Only pathological caller budgets smaller than the fixed authority labels
            # reach this fallback; remain bounded and visibly mark truncation.
            text = text[:max(0, max_chars - 2)].rstrip() + '…\n'
    return text


def _pending_dir(db_path):
    path = os.path.join(_continuity_runtime_dir(db_path), 'pending')
    _ensure_private_dir(path)
    return path


def write_pending_emergency(db_path, payload, reason='continuity_db_unavailable'):
    clean = redact_value(payload)
    clean.setdefault('payload_version', 1)
    clean['_pending_reason'] = reason
    digest = payload_hash(clean)
    name = f"snapshot-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{digest[:12]}.json"
    path = os.path.join(_pending_dir(db_path), name)
    atomic_write_json(path, clean)
    return path


def _insert_emergency_snapshot(cconn, host_session_key, agent_id, checkpoint_id,
                               phase, trigger, payload, idempotency_key=None):
    clean = redact_value(payload)
    clean.setdefault('payload_version', 1)
    digest = payload_hash(clean)
    if idempotency_key:
        row = cconn.execute(
            'SELECT snapshot_id FROM emergency_snapshots WHERE idempotency_key = ?',
            (idempotency_key,)
        ).fetchone()
        if row:
            return row['snapshot_id'], True
    snap_id = _next_continuity_id(
        cconn, 'emergency_snapshots', 'snapshot_id', 'SNAP-'
    )
    cconn.execute(
        """INSERT INTO emergency_snapshots
           (snapshot_id, host_session_key, agent_id, checkpoint_id, phase, trigger,
            payload_json, payload_sha256, created_ts, idempotency_key)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (snap_id, host_session_key, agent_id, checkpoint_id, phase, trigger,
         canonical_json(clean), digest, utc_now(), idempotency_key)
    )
    return snap_id, False


def import_pending_snapshots(cconn, dconn, args):
    imported, failed = [], []
    pending = _pending_dir(args.db_path)
    for name in sorted(os.listdir(pending)):
        if not name.endswith('.json'):
            continue
        path = os.path.join(pending, name)
        try:
            raw = _read_json_file(path, 'pending emergency snapshot')
            event = raw.get('event') if isinstance(raw.get('event'), dict) else raw
            key, agent_id, _ = _ensure_host_and_agent(cconn, dconn, args, event)
            cp = raw.get('checkpoint_id')
            idem = raw.get('idempotency_key') or 'pending:' + payload_hash(raw)
            snap_id, _ = _insert_emergency_snapshot(
                cconn, key, agent_id, cp, raw.get('phase') or 'crash_recovery',
                raw.get('trigger') or 'unknown', raw, idem
            )
            cconn.commit()
            os.remove(path)
            imported.append((name, snap_id))
        except Exception as e:  # noqa: BLE001 — preserve bad files for manual repair
            failed.append((name, str(e)))
    return imported, failed


def _continuity_after_durable_save(dconn, args):
    """Reset the gap and clear only a marker whose capsule was actually read."""
    cpath = continuity_db_path(args.db_path)
    if not os.path.exists(cpath):
        return
    cconn, cpath, locked, cfg = _continuity_open(args, write=True, create=False)
    if cconn is None:
        return
    wrote = False
    try:
        row = cconn.execute(
            """SELECT * FROM agent_state
               WHERE agent_id = 'root'
               ORDER BY updated_ts DESC LIMIT 1"""
        ).fetchone()
        if not row:
            return
        last_step = _last_step_id(dconn)
        now = utc_now()
        clear = bool(
            row['resume_required'] and
            row['resume_read_generation'] is not None and
            int(row['resume_read_generation']) == int(row['compaction_generation'])
        )
        cconn.execute(
            """UPDATE agent_state SET last_durable_step_id = ?,
               tool_calls_since_checkpoint = 0, checkpoint_due = 0,
               resume_required = CASE WHEN ? THEN 0 ELSE resume_required END,
               recovered_generation = CASE WHEN ? THEN compaction_generation
                                            ELSE recovered_generation END,
               updated_ts = ? WHERE host_session_key = ? AND agent_id = ?""",
            (last_step, int(clear), int(clear), now,
             row['host_session_key'], row['agent_id'])
        )
        if clear:
            idem = (f"recovered:{row['host_session_key']}:{row['agent_id']}:"
                    f"{row['compaction_generation']}")
            existing = cconn.execute(
                'SELECT compaction_event_id FROM compaction_events WHERE idempotency_key = ?',
                (idem,)
            ).fetchone()
            if not existing:
                event_id = _next_continuity_id(
                    cconn, 'compaction_events', 'compaction_event_id', 'COMP-'
                )
                cconn.execute(
                    """INSERT INTO compaction_events
                       (compaction_event_id, host_session_key, agent_id, generation,
                        phase, trigger, checkpoint_id, created_ts, idempotency_key)
                       VALUES (?, ?, ?, ?, 'recovered', 'post_recovery_save', ?, ?, ?)""",
                    (event_id, row['host_session_key'], row['agent_id'],
                     row['compaction_generation'], row['last_checkpoint_id'], now, idem)
                )
        cconn.commit()
        _refresh_agent_projections_warn(
            dconn, cconn, args.db_path, row['host_session_key'], row['agent_id'], cfg
        )
        cconn.commit()
        wrote = True
    finally:
        _continuity_close(cconn, cpath, locked, wrote_data=wrote)


# ── INDEX validation (shared by boot + healthcheck) ────────────────────────

_LATEST_SECTION_RE = re.compile(r'^##\s+Latest\s*$(.*?)(?=^##\s|\Z)', re.MULTILINE | re.DOTALL)


def _normalize_index_status(value):
    return re.sub(r'[\s-]+', '_', str(value or '').strip().lower())


def _numeric_id(value):
    match = re.search(r'-(\d+)$', str(value or ''))
    return int(match.group(1)) if match else -1


def _activity_epoch(value):
    parsed = _parse_utc(value)
    return parsed.timestamp() if parsed else 0.0


def _one_line_text(value):
    value = redact_text(str(value or ''))
    value = ''.join(
        ' ' if unicodedata.category(ch).startswith('C') else ch
        for ch in value
    )
    return re.sub(r'\s+', ' ', value).strip()


def _truncate_index_text(value, limit):
    text = _one_line_text(value)
    if len(text) <= limit:
        return text
    if limit <= 1:
        return '…'[:limit]
    body = text[:limit - 1]
    split = body.rfind(' ')
    if split > 0:
        body = body[:split]
    return body.rstrip() + '…'


def _sanitize_index_group(value):
    text = _one_line_text(value)
    text = re.sub(r'^(?:#{1,6}|[-+*]|\d+[.)])\s*', '', text).strip()
    return _truncate_index_text(text, INDEX_POLICY_GROUP_MAX_CHARS) or 'General'


def _middle_elide_path(value, limit):
    text = _one_line_text(value)
    if len(text) <= limit:
        return text
    if limit < 5:
        return text[:max(0, limit - 1)] + '…'
    final = text.rstrip('/').rsplit('/', 1)[-1]
    tail_count = min(len(final) + 1, math.floor(0.60 * (limit - 1)))
    head_count = max(0, limit - 1 - tail_count)
    return text[:head_count] + '…' + text[-tail_count:]


def _inline_code(value):
    text = _one_line_text(value)
    longest = max((len(run) for run in re.findall(r'`+', text)), default=0)
    fence = '`' * (longest + 1)
    return f'{fence}{text}{fence}'


def _inline_code_fitted(value, budget):
    """Middle-elide until the path plus a valid Markdown fence fits the budget."""
    raw = _one_line_text(value)
    if budget < 2:
        return ''
    limit = min(len(raw), max(1, budget - 2))
    while limit >= 1:
        candidate = _middle_elide_path(raw, limit)
        rendered = _inline_code(candidate)
        if len(rendered) <= budget:
            return rendered
        limit -= 1
    return _inline_code('')


def _task_class(status):
    if status in TASK_ATTENTION_0:
        return 'active', 0, '⚠️'
    if status in TASK_ATTENTION_1:
        return 'active', 1, '⏸️'
    if status in TASK_UNDERWAY:
        return 'active', 2, '⏳'
    if status in TASK_QUEUED:
        return 'active', 3, '📋'
    if status in TASK_TERMINAL:
        return 'terminal', 5, '✅'
    return 'unknown', 4, '❓'


def _decision_class(status):
    if status in DECISION_UNRESOLVED:
        return 'unresolved', 0, '🔄'
    if status in DECISION_SETTLED:
        return 'settled', 1, '✅'
    if status in DECISION_RETIRED:
        return 'retired', 2, '↩️'
    return 'unknown', 0, '❓'


def _entity_sort_key(item, section):
    pinned = 0 if item['visibility'] == 'pinned' else 1
    if section == 'active_task':
        prefix = (item['rank'], pinned)
    elif section == 'decision':
        cls_rank = {'unresolved': 0, 'unknown': 0, 'settled': 1, 'retired': 1}
        prefix = (cls_rank[item['class']], pinned)
    else:
        prefix = (pinned,)
    return prefix + (
        -_activity_epoch(item['activity_ts']),
        -_numeric_id(item['id']),
        str(item['id']),
    )


def _entity_line(item):
    pointer = item.get('last_step_id') or 'none'
    if item['kind'] == 'task':
        prefix = f"- {item['icon']} {item['id']} [{item['status']}] "
        suffix = f" (last_step: {pointer})"
        room = max(1, INDEX_ENTRY_MAX_CHARS - len(prefix) - len(suffix))
        return prefix + _truncate_index_text(item['summary'], room) + suffix
    if item['kind'] == 'decision':
        prefix = f"- {item['icon']} {item['id']} [{item['status']}] "
        suffix = f" (last_step: {pointer})"
        room = max(1, INDEX_ENTRY_MAX_CHARS - len(prefix) - len(suffix))
        return prefix + _truncate_index_text(item['summary'], room) + suffix

    prefix = f"- {item['id']} "
    suffix = f" (last_step: {pointer})"
    description = _one_line_text(item.get('description'))
    separator = ' - ' if description else ''
    code_budget = min(
        104,
        max(3, INDEX_ENTRY_MAX_CHARS - len(prefix) - len(suffix) - len(separator)),
    )
    code_path = _inline_code_fitted(item.get('path'), code_budget)
    fixed = prefix + code_path
    fixed += separator
    room = max(0, INDEX_ENTRY_MAX_CHARS - len(fixed) - len(suffix))
    return fixed + _truncate_index_text(description, room) + suffix


def _generated_snapshot(conn, limit):
    last = conn.execute(
        "SELECT step_id, summary FROM steps "
        "ORDER BY CAST(substr(step_id, 6) AS INTEGER) DESC LIMIT 1"
    ).fetchone()
    active_rows = conn.execute(
        'SELECT task_id, status FROM tasks ORDER BY '
        'CAST(substr(task_id, 6) AS INTEGER) DESC'
    ).fetchall()
    active_ids = [
        row['task_id'] for row in active_rows
        if _task_class(_normalize_index_status(row['status']))[0] != 'terminal'
    ]
    decisions = conn.execute('SELECT COUNT(*) AS c FROM decisions').fetchone()['c']
    artifacts = conn.execute('SELECT COUNT(*) AS c FROM artifacts').fetchone()['c']
    bullets = []
    if last:
        bullets.append(
            f"Latest durable work: {last['step_id']} - "
            f"{_truncate_index_text(last['summary'], 340)}."
        )
    else:
        bullets.append('No durable steps recorded yet.')
    if active_ids:
        shown = ', '.join(active_ids[:3])
        bullets.append(f'Active work: {len(active_ids)} task(s) - {shown}.')
    else:
        bullets.append('No active tasks.')
    bullets.append(
        f'Durable catalog: {decisions} decision(s), {artifacts} artifact(s); '
        'full history remains searchable in SQLite.'
    )
    return bullets[:limit], 'generated', last['step_id'] if last else None


def _snapshot_for_projection(conn, limit):
    if _has_table(conn, 'index_snapshot'):
        row = conn.execute(
            'SELECT bullets_json, source, as_of_step_id FROM index_snapshot '
            'WHERE singleton = 1'
        ).fetchone()
        if row:
            try:
                raw = json.loads(row['bullets_json'])
            except (TypeError, ValueError):
                raw = []
            bullets = [
                _truncate_index_text(value, INDEX_SNAPSHOT_BULLET_MAX_CHARS)
                for value in raw if isinstance(value, str) and _one_line_text(value)
            ]
            if bullets:
                return bullets[:limit], row['source'], row['as_of_step_id']
    return _generated_snapshot(conn, limit)


def _load_index_items(conn):
    policies = {}
    orphan_policies = []
    if _has_table(conn, 'index_item_policy'):
        for row in conn.execute('SELECT * FROM index_item_policy').fetchall():
            policies[(row['kind'], row['ref_id'])] = row

    step_times = {
        row['step_id']: row['ts']
        for row in conn.execute('SELECT step_id, ts FROM steps').fetchall()
    }

    def activity(row):
        updated = str(row['updated_ts'] or '').strip()
        if updated:
            return updated
        return step_times.get(row['last_step_id'], '')

    items = []
    existing = set()
    for row in conn.execute('SELECT * FROM tasks').fetchall():
        key = ('task', row['task_id'])
        existing.add(key)
        policy = policies.get(key)
        status = _normalize_index_status(row['status'])
        cls, rank, icon = _task_class(status)
        items.append({
            'kind': 'task', 'id': row['task_id'], 'status': status,
            'class': cls, 'rank': rank, 'icon': icon,
            'summary': row['summary'], 'last_step_id': row['last_step_id'],
            'activity_ts': activity(row),
            'visibility': policy['visibility'] if policy else 'auto',
            'group': _sanitize_index_group(policy['group_name'] if policy else None),
        })
    for row in conn.execute('SELECT * FROM decisions').fetchall():
        key = ('decision', row['decision_id'])
        existing.add(key)
        policy = policies.get(key)
        status = _normalize_index_status(row['status'])
        cls, rank, icon = _decision_class(status)
        items.append({
            'kind': 'decision', 'id': row['decision_id'], 'status': status,
            'class': cls, 'rank': rank, 'icon': icon,
            'summary': row['summary'], 'last_step_id': row['last_step_id'],
            'activity_ts': activity(row),
            'visibility': policy['visibility'] if policy else 'auto',
            'group': _sanitize_index_group(policy['group_name'] if policy else None),
        })
    for row in conn.execute('SELECT * FROM artifacts').fetchall():
        key = ('artifact', row['artifact_id'])
        existing.add(key)
        policy = policies.get(key)
        items.append({
            'kind': 'artifact', 'id': row['artifact_id'], 'status': 'current',
            'class': 'artifact', 'rank': 0, 'icon': '',
            'path': row['path'], 'description': row['description'],
            'last_step_id': row['last_step_id'],
            'activity_ts': activity(row),
            'visibility': policy['visibility'] if policy else 'auto',
            'group': _sanitize_index_group(policy['group_name'] if policy else None),
        })
    orphan_policies.extend(
        {'kind': kind, 'id': ref_id} for kind, ref_id in policies if (kind, ref_id) not in existing
    )
    return items, orphan_policies


def render_index_projection(conn, db_path, generated_ts=None):
    """Pure INDEX v2 renderer: returns text, metrics, selections and findings."""
    generated_ts = generated_ts or utc_now()
    cfg = index_config(os.path.dirname(db_path))
    state = _index_projection_state(conn)
    source_revision = state['source_revision'] if state else 0
    snapshot, snapshot_source, snapshot_as_of = _snapshot_for_projection(
        conn, cfg['state_bullets']
    )
    items, orphan_policies = _load_index_items(conn)
    findings = list(cfg['warnings'])
    unknown_tasks = []
    unknown_decisions = []
    hidden_ignored = []

    mandatory_active = []
    mandatory_completed = []
    mandatory_decisions = []
    mandatory_artifacts = []
    pools = {'completed_task': [], 'decision': [], 'artifact': []}

    for item in items:
        pinned = item['visibility'] == 'pinned'
        hidden = item['visibility'] == 'hidden'
        if item['kind'] == 'task':
            if item['class'] == 'unknown':
                unknown_tasks.append(item['id'])
            if item['class'] != 'terminal':
                if hidden:
                    hidden_ignored.append(item['id'])
                mandatory_active.append(item)
            elif pinned:
                mandatory_completed.append(item)
            elif not hidden:
                pools['completed_task'].append(item)
        elif item['kind'] == 'decision':
            if item['class'] == 'unknown':
                unknown_decisions.append(item['id'])
            if item['class'] in ('unresolved', 'unknown'):
                if hidden:
                    hidden_ignored.append(item['id'])
                mandatory_decisions.append(item)
            elif pinned:
                mandatory_decisions.append(item)
            elif item['class'] == 'settled' and not hidden:
                pools['decision'].append(item)
        elif pinned:
            mandatory_artifacts.append(item)
        elif not hidden:
            pools['artifact'].append(item)

    all_displayable = (
        mandatory_active + mandatory_completed + mandatory_decisions +
        mandatory_artifacts + [item for pool in pools.values() for item in pool]
    )
    named_active = {}
    recency = {}
    for item in all_displayable:
        group = item['group']
        recency[group] = max(recency.get(group, ''), item['activity_ts'])
        if item in mandatory_active and group != 'General':
            current = named_active.get(group)
            candidate = (item['rank'], -_activity_epoch(item['activity_ts']))
            if current is None or candidate < current:
                named_active[group] = candidate
    leading = sorted(
        named_active,
        key=lambda group: (named_active[group][0], named_active[group][1], group.casefold()),
    )
    remaining = sorted(
        (group for group in recency if group not in named_active and group != 'General'),
        key=lambda group: (-_activity_epoch(recency[group]), group.casefold()),
    )
    group_order = leading + remaining
    if 'General' in recency:
        group_order.append('General')
    group_rank = {group: pos for pos, group in enumerate(group_order)}

    def ordered(values, section):
        return sorted(
            values,
            key=lambda item: (
                group_rank.get(item['group'], len(group_rank)),
                *_entity_sort_key(item, section),
            ),
        )

    mandatory_active = ordered(mandatory_active, 'active_task')
    mandatory_completed = ordered(mandatory_completed, 'terminal_task')
    mandatory_decisions = ordered(mandatory_decisions, 'decision')
    mandatory_artifacts = ordered(mandatory_artifacts, 'artifact')
    pools['completed_task'] = ordered(pools['completed_task'], 'terminal_task')
    pools['decision'] = ordered(pools['decision'], 'decision')
    pools['artifact'] = ordered(pools['artifact'], 'artifact')

    def render_section(lines, title, values, always=False):
        if not values and not always:
            return
        lines.extend([f'## {title}'])
        if not values:
            lines.extend(['(none)', ''])
            return
        groups = []
        for value in values:
            if value['group'] not in groups:
                groups.append(value['group'])
        show_heading = len(groups) > 1 or groups[0] != 'General'
        for group in groups:
            group_values = [value for value in values if value['group'] == group]
            if show_heading:
                lines.append(f'### {group}')
            lines.extend(_entity_line(value) for value in group_values)
        lines.append('')

    latest_session = conn.execute(
        'SELECT session_id, end_ts FROM sessions ORDER BY start_ts DESC LIMIT 1'
    ).fetchone()
    last_step = _last_step_id(conn)

    def assemble(selected):
        completed = ordered(mandatory_completed + selected['completed_task'], 'terminal_task')
        decisions = ordered(mandatory_decisions + selected['decision'], 'decision')
        artifacts = ordered(mandatory_artifacts + selected['artifact'], 'artifact')
        config_prefix = cfg['config_sha256'][:16]
        lines = [
            '<!-- GENERATED: '
            f'format={INDEX_FORMAT_VERSION} generator={SKILL_VERSION} '
            f'source_revision={source_revision} generated={generated_ts} '
            f'snapshot_source={snapshot_source} snapshot_as_of={snapshot_as_of or "none"} '
            f'config_sha256={config_prefix} -->',
            '# Project Index', '', '## State Snapshot',
        ]
        lines.extend(f'- {bullet}' for bullet in snapshot)
        lines.append('')
        render_section(lines, 'Active Tasks', mandatory_active, always=True)
        render_section(lines, 'Recently Completed Tasks', completed)
        render_section(lines, 'Decisions', decisions, always=True)
        render_section(lines, 'Artifacts', artifacts, always=True)
        lines.extend([
            '## Latest',
            f"- last_session: {latest_session['session_id'] if latest_session else 'none'}",
            f"- last_session_status: "
            f"{('closed' if latest_session and latest_session['end_ts'] else 'open') if latest_session else 'none'}",
            f"- last_step: {last_step or 'none'}",
        ])
        return '\n'.join(lines).rstrip() + '\n'

    empty = {'completed_task': [], 'decision': [], 'artifact': []}
    mandatory_text = assemble(empty)
    mandatory_lines = len(mandatory_text.splitlines())
    mandatory_chars = len(mandatory_text)
    if mandatory_lines > cfg['max_lines'] or mandatory_chars > cfg['max_chars']:
        overflow = 'mandatory_above_max'
    elif mandatory_lines > cfg['target_lines'] or mandatory_chars > cfg['target_chars']:
        overflow = 'mandatory_above_target'
    else:
        overflow = 'none'

    selected = {key: [] for key in empty}
    if overflow == 'none':
        pinned_counts = {
            'completed_task': len(mandatory_completed),
            'decision': sum(
                1 for item in mandatory_decisions
                if item['visibility'] == 'pinned' and item['class'] in ('settled', 'retired')
            ),
            'artifact': len(mandatory_artifacts),
        }
        quotas = {
            'completed_task': max(0, INDEX_OPTIONAL_COMPLETED_TASKS - pinned_counts['completed_task']),
            'decision': max(0, INDEX_OPTIONAL_SETTLED_DECISIONS - pinned_counts['decision']),
            'artifact': max(0, INDEX_OPTIONAL_ARTIFACTS - pinned_counts['artifact']),
        }
        queue_map = {}
        for kind, values in pools.items():
            by_group = {}
            limit = max(INDEX_CANDIDATE_MIN_POOL, 2 * cfg['max_lines'])
            for group in group_order:
                by_group[group] = [v for v in values if v['group'] == group][:limit]
            queue_map[kind] = by_group
        cursors = {kind: 0 for kind in pools}

        def pop_candidate(kind):
            if not group_order:
                return None
            for offset in range(len(group_order)):
                pos = (cursors[kind] + offset) % len(group_order)
                group = group_order[pos]
                queue = queue_map[kind].get(group, [])
                if queue:
                    cursors[kind] = (pos + 1) % len(group_order)
                    return queue.pop(0)
            return None

        cycle = ('decision', 'artifact', 'decision', 'artifact', 'completed_task')
        while True:
            added = 0
            tried = 0
            for kind in cycle:
                if len(selected[kind]) >= quotas[kind]:
                    continue
                # Keep testing later candidates after an oversized one. A complete
                # no-add cycle therefore means every remaining candidate was tested.
                while len(selected[kind]) < quotas[kind]:
                    candidate = pop_candidate(kind)
                    if candidate is None:
                        break
                    tried += 1
                    trial = {key: list(values) for key, values in selected.items()}
                    trial[kind].append(candidate)
                    candidate_text = assemble(trial)
                    if (len(candidate_text.splitlines()) <= cfg['target_lines'] and
                            len(candidate_text) <= cfg['target_chars']):
                        selected = trial
                        added += 1
                        break
            if not tried or not added or all(
                len(selected[kind]) >= quotas[kind] for kind in quotas
            ):
                break

    text = assemble(selected)
    encoded = text.encode('utf-8')
    displayed = mandatory_active + mandatory_completed + mandatory_decisions + mandatory_artifacts
    displayed += [item for values in selected.values() for item in values]
    mandatory = (
        mandatory_active + mandatory_completed + mandatory_decisions + mandatory_artifacts
    )
    visible_group_counts = {}
    for item in displayed:
        visible_group_counts[item['group']] = visible_group_counts.get(item['group'], 0) + 1
    optional_eligible = sum(len(values) for values in pools.values())
    optional_count = sum(len(values) for values in selected.values())
    line_lengths = [len(line) for line in text.splitlines()]
    if unknown_tasks:
        findings.append('unknown task statuses: ' + ', '.join(unknown_tasks[:5]))
    if unknown_decisions:
        findings.append('unknown decision statuses: ' + ', '.join(unknown_decisions[:5]))
    if hidden_ignored:
        findings.append('hidden policy ignored for mandatory items: ' + ', '.join(hidden_ignored[:5]))
    if orphan_policies:
        findings.append('orphan INDEX policy rows: ' + ', '.join(
            item['id'] for item in orphan_policies[:5]
        ))
    return {
        'text': text,
        'generated_ts': generated_ts,
        'source_revision': source_revision,
        'config': cfg,
        'config_sha256': cfg['config_sha256'],
        'content_sha256': hashlib.sha256(encoded).hexdigest(),
        'line_count': len(text.splitlines()),
        'char_count': len(text),
        'byte_count': len(encoded),
        'token_estimate': math.ceil(len(encoded) / 4),
        'longest_line_chars': max(line_lengths, default=0),
        'mandatory_entries': len(
            mandatory_active + mandatory_completed + mandatory_decisions + mandatory_artifacts
        ),
        'optional_entries': optional_count,
        'omitted_optional_entries': max(0, optional_eligible - optional_count),
        'group_count': len({item['group'] for item in displayed}),
        'overflow_mode': overflow,
        'snapshot_source': snapshot_source,
        'snapshot_as_of_step_id': snapshot_as_of,
        'snapshot_bullets': snapshot,
        'selected_ids': [item['id'] for item in displayed],
        'mandatory_ids': [item['id'] for item in mandatory],
        'visible_group_counts': visible_group_counts,
        'findings': findings,
    }


class ProjectionRefreshError(RuntimeError):
    pass


def projection_freshness(conn, db_path, deterministic=True):
    state = _index_projection_state(conn)
    reasons = []
    cfg = index_config(os.path.dirname(db_path))
    index_path = os.path.join(os.path.dirname(db_path), 'INDEX.md')
    if not state:
        return {'trusted': False, 'reasons': ['schema-6 projection state is missing'],
                'state': None, 'config': cfg}
    if state['source_revision'] != state['projected_revision']:
        reasons.append('source and projected revisions differ')
    if state['format_version'] != INDEX_FORMAT_VERSION:
        reasons.append('projection format differs')
    if state['generator_version'] != SKILL_VERSION:
        reasons.append('projection generator differs')
    if state['config_sha256'] != cfg['config_sha256']:
        reasons.append('projection configuration differs')
    try:
        with open(index_path, 'rb') as handle:
            content = handle.read()
    except OSError:
        content = None
        reasons.append('INDEX.md is missing')
    if content is not None:
        digest = hashlib.sha256(content).hexdigest()
        if digest != state['content_sha256']:
            reasons.append('INDEX.md content hash differs')
        try:
            first = content.decode('utf-8').splitlines()[0]
        except (UnicodeDecodeError, IndexError):
            first = ''
        revision = re.search(r'\bsource_revision=(\d+)\b', first)
        config_prefix = re.search(r'\bconfig_sha256=([0-9a-f]{16})\b', first)
        if not revision or int(revision.group(1)) != state['source_revision']:
            reasons.append('INDEX header revision differs')
        if not config_prefix or config_prefix.group(1) != cfg['config_sha256'][:16]:
            reasons.append('INDEX header configuration differs')
    if not reasons and deterministic and state['generated_ts']:
        rerender = render_index_projection(conn, db_path, generated_ts=state['generated_ts'])
        if rerender['content_sha256'] != state['content_sha256']:
            reasons.append('deterministic renderer invariant differs')
    return {'trusted': not reasons, 'reasons': reasons, 'state': state, 'config': cfg}


def _projection_result_from_state(state, status='current'):
    if not state:
        return {'ok': False, 'status': 'unavailable'}
    return {
        'ok': True,
        'status': status,
        'source_revision': state['source_revision'],
        'projected_revision': state['projected_revision'],
        'line_count': state['line_count'],
        'char_count': state['char_count'],
        'byte_count': state['byte_count'],
        'token_estimate': state['token_estimate'],
        'mandatory_entries': state['mandatory_entries'],
        'optional_entries': state['optional_entries'],
        'omitted_optional_entries': state['omitted_optional_entries'],
        'group_count': state['group_count'],
        'overflow_mode': state['overflow_mode'],
    }


def _projection_success_line(result, repaired=False):
    if repaired:
        return (
            f"INDEX refreshed from durable revision {result['source_revision']} "
            f"({result['line_count']} lines, {result['char_count']} chars, "
            f"~{result['token_estimate']} tokens)."
        )
    return (
        f"INDEX refreshed: revision {result['source_revision']}, "
        f"{result['line_count']} lines, {result['char_count']} chars, "
        f"{result['byte_count']} bytes, ~{result['token_estimate']} tokens, "
        f"mandatory {result['mandatory_entries']}, optional {result['optional_entries']}, "
        f"omitted {result['omitted_optional_entries']}, groups {result['group_count']}, "
        f"overflow {result['overflow_mode']}."
    )


def _record_projection_failure(conn, error):
    if not _has_table(conn, 'index_projection_state'):
        return
    conn.execute(
        """UPDATE index_projection_state
           SET last_attempt_ts = ?, last_error = ?
           WHERE singleton = 1""",
        (utc_now(), _clip(redact_text(str(error)), 500)),
    )
    conn.commit()


def refresh_index_projection(conn, args, force=False, quiet=False, repaired=False):
    """Write INDEX v2 and only then persist the clean marker in schema 6."""
    if not _index_schema_current(conn):
        raise ProjectionRefreshError('durable schema 6 projection tables/triggers are missing')
    freshness = projection_freshness(conn, args.db_path)
    if freshness['trusted'] and not force:
        result = _projection_result_from_state(freshness['state'])
        if not quiet:
            print(
                f"INDEX current: revision {result['source_revision']}, "
                f"{result['line_count']} lines, {result['char_count']} chars, "
                f"~{result['token_estimate']} tokens."
            )
        return result

    rendered = render_index_projection(conn, args.db_path)
    index_path = os.path.join(os.path.dirname(args.db_path), 'INDEX.md')
    try:
        try:
            mode = os.stat(index_path).st_mode & 0o777
        except OSError:
            mode = 0o600
        refresh_lock_heartbeat(args.db_path)
        atomic_write_text(
            index_path, rendered['text'], mode=mode, owner_db_path=args.db_path
        )
        assert_lock_owner(args.db_path)
        conn.execute(
            """UPDATE index_projection_state
               SET projected_revision = source_revision,
                   format_version = ?, generator_version = ?, config_sha256 = ?,
                   content_sha256 = ?, generated_ts = ?, last_attempt_ts = ?,
                   dirty_ts = NULL, dirty_reason = NULL, last_error = NULL,
                   line_count = ?, char_count = ?, byte_count = ?, token_estimate = ?,
                   longest_line_chars = ?, mandatory_entries = ?, optional_entries = ?,
                   omitted_optional_entries = ?, group_count = ?, overflow_mode = ?
               WHERE singleton = 1""",
            (
                INDEX_FORMAT_VERSION, SKILL_VERSION, rendered['config_sha256'],
                rendered['content_sha256'], rendered['generated_ts'], utc_now(),
                rendered['line_count'], rendered['char_count'], rendered['byte_count'],
                rendered['token_estimate'], rendered['longest_line_chars'],
                rendered['mandatory_entries'], rendered['optional_entries'],
                rendered['omitted_optional_entries'], rendered['group_count'],
                rendered['overflow_mode'],
            ),
        )
        conn.commit()
    except Exception as error:  # noqa: BLE001
        _record_projection_failure(conn, error)
        raise ProjectionRefreshError(str(error)) from error

    state = _index_projection_state(conn)
    result = _projection_result_from_state(state, status='refreshed')
    result['selected_ids'] = rendered['selected_ids']
    result['findings'] = rendered['findings']
    if not quiet:
        print(_projection_success_line(result, repaired=repaired))
    return result


def _index_latest_section(content):
    """The body of INDEX.md's `## Latest` block, or None if there isn't one."""
    m = _LATEST_SECTION_RE.search(content)
    return m.group(1) if m else None


def _index_pointer_issues(conn, index_path):
    """Return a list of pointer-mismatch descriptions between INDEX.md and the DB.

    Parsing is anchored to the `## Latest` section, and pointer lines must stand alone.
    Both guards matter: task lines carry an inline `(last_step: STEP-NNNN)` annotation,
    and matching that instead of the real pointer produced a false mismatch warning on
    every INDEX with an active task.
    """
    issues = []
    with open(index_path) as f:
        content = f.read()

    area = _index_latest_section(content)
    if area is None:
        issues.append("INDEX.md has no '## Latest' section (the pointer block) -- "
                      "run the Rebuild Rule (rebuild_index)")
        area = content  # still parse, but only standalone pointer lines can match

    step_match = re.search(r'^\s*[-*]?\s*last_step:\s*(STEP-\d+)\s*$', area, re.MULTILINE)
    if step_match:
        idx_step = step_match.group(1)
        db_step = _last_step_id(conn)
        if db_step and db_step != idx_step:
            issues.append(f"INDEX last_step ({idx_step}) != DB last_step ({db_step})")

    sess_match = re.search(r'^\s*[-*]?\s*last_session:\s*(S-[\d-]+)\s*$', area, re.MULTILINE)
    if sess_match:
        idx_sess = sess_match.group(1)
        db_sess = conn.execute(
            "SELECT session_id FROM sessions ORDER BY start_ts DESC LIMIT 1"
        ).fetchone()
        if db_sess and db_sess['session_id'] != idx_sess:
            issues.append(
                f"INDEX last_session ({idx_sess}) != DB last_session ({db_sess['session_id']})"
            )
    return issues


# ── Meta helpers ───────────────────────────────────────────────────────────

def _get_meta(conn, key):
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row['value'] if row else None
    except sqlite3.OperationalError:
        return None


def _set_meta(conn, key, value):
    conn.execute("""
        INSERT INTO meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = ?
    """, (key, value, value))


def _version_int(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def db_is_newer_than_script(conn):
    """Downgrade guard: True when the DB schema is newer than this script understands."""
    db_v = _version_int(_get_meta(conn, 'schema_version'))
    return db_v is not None and db_v > int(SCHEMA_VERSION)


def capability_line(conn, db_path, db_dir, allow_probe=True):
    """One-line description of the active retrieval tier."""
    cfg = embed_config(db_dir)
    have_fts = fts_available(conn)
    tier2 = False
    detail = ''
    if cfg['mode'] != 'off':
        ok, info = embed_ready(conn, db_path, cfg, allow_probe=allow_probe)
        tier2 = ok
        if not ok:
            detail = f" (tier 2 off: {info.get('error') or 'model not present'})"
    else:
        detail = ' (tier 2 disabled in config)'
    if tier2:
        n = 0
        try:
            n = conn.execute("SELECT COUNT(*) AS c FROM embeddings WHERE model = ?",
                             (cfg['model'],)).fetchone()['c']
        except sqlite3.DatabaseError:
            pass
        return (f"capabilities: tier 2 (fts5 + vectors, model {cfg['model']}, "
                f"{n} vector(s))")
    if have_fts:
        return f"capabilities: tier 1 (fts5 + tags){detail}"
    return f"capabilities: tier 0 (LIKE only — FTS5 unavailable){detail}"


# ── Commands ───────────────────────────────────────────────────────────────

def cmd_version(conn, args):
    """Print script and DB versions (drives the boot self-upgrade check)."""
    print(f"script_schema_version: {SCHEMA_VERSION}")
    print(f"script_skill_version: {SKILL_VERSION}")
    print(f"db_schema_version: {_get_meta(conn, 'schema_version') or '(not set)'}")
    print(f"db_skill_version: {_get_meta(conn, 'skill_version') or '(not set)'}")
    policy = index_config(os.path.dirname(args.db_path))
    print(f"index_format_version: {INDEX_FORMAT_VERSION}")
    print(f"index_policy: target={policy['target_lines']} "
          f"review={policy['review_lines']} max={policy['max_lines']}")
    cpath = continuity_db_path(args.db_path)
    continuity_version = '(not initialised)'
    adapter_state = _effective_adapter_state(None, args)
    if os.path.exists(cpath):
        try:
            cconn = _open_continuity_db(
                cpath, direct_io=direct_io_enabled(getattr(args, '_direct_io', None)),
                create=False, write=False
            )
            continuity_version = _cmeta_get(cconn, 'schema_version') or '(not set)'
            adapter_state = _effective_adapter_state(cconn, args)
            _finish_continuity_db(cconn, wrote_data=False)
        except Exception as e:  # noqa: BLE001
            continuity_version = f'(unreadable: {type(e).__name__})'
    print(f"continuity_schema_version: {continuity_version}")
    print(f"host_adapter_mode: {adapter_state['adapter_mode']}")
    print(f"hook_capabilities_source: {adapter_state['hook_capabilities_source']}")
    print(f"hook_capabilities: {','.join(adapter_state['hook_capabilities']) or 'none detected'}")
    print(f"hook_last_seen_ts: {adapter_state['hook_last_seen_ts'] or 'none'}")
    print(f"hook_last_event: {adapter_state['hook_last_event'] or 'none'}")
    print(f"hook_heartbeat_fresh: {str(adapter_state['hook_heartbeat_fresh']).lower()}")
    age = adapter_state.get('hook_heartbeat_age_seconds')
    print(f"hook_heartbeat_age_seconds: {age if age is not None else 'unknown'}")
    print(f"retrieval_tier: {capability_line(conn, args.db_path, os.path.dirname(args.db_path), allow_probe=False)}")
    meta = _conn_meta.get(id(conn), {})
    print(f"io_mode: {'direct (WAL)' if meta.get('direct') else 'copy-writeback'}")
    try:
        print(f"journal_mode: {conn.execute('PRAGMA journal_mode').fetchone()[0]}")
    except sqlite3.DatabaseError:
        pass
    print(f"script_path: {os.path.abspath(__file__)}")


def cmd_set_meta(conn, args):
    """Set a meta key (e.g. embed_setup_declined=1)."""
    _set_meta(conn, args.key, args.value)
    conn.commit()
    print(f"meta.{args.key} = {args.value}")


def cmd_boot(conn, args):
    """Validate pointers and load boot context."""
    db_dir = os.path.dirname(args.db_path)

    # Schema version + self-upgrade signal
    version = _get_meta(conn, 'schema_version')
    if version == SCHEMA_VERSION:
        print(f"Schema v{version} OK")
    elif version:
        print(f"Schema v{version} outdated (current v{SCHEMA_VERSION}) -- run 'migrate' "
              f"(or the one-click upgrade: see SKILL.md 'Boot self-upgrade')")
    else:
        print("Schema version not set -- run 'migrate'")

    if db_is_newer_than_script(conn):
        print(f"WARNING: this DB is schema v{version} but this script only understands "
              f"v{SCHEMA_VERSION}. Writes are BLOCKED (downgrade guard). Update "
              f"project_memory/scripts/memory_db.py from the installed skill.")

    db_skill = _get_meta(conn, 'skill_version')
    if db_skill and db_skill != SKILL_VERSION:
        print(f"Script v{SKILL_VERSION} vs DB-stamped skill v{db_skill} -- "
              f"upgrade available.")

    # Latest session
    row = conn.execute(
        "SELECT * FROM sessions ORDER BY start_ts DESC LIMIT 1"
    ).fetchone()
    if row:
        print(f"Latest session: {row['session_id']} (started {row['start_ts']})")
    else:
        print("No sessions found.")

    # Stale open sessions
    open_sessions = conn.execute(
        "SELECT session_id, start_ts FROM sessions WHERE end_ts IS NULL ORDER BY start_ts DESC"
    ).fetchall()
    for s in open_sessions:
        h = _age_hours(s['start_ts'])
        if h is not None and h > 24:
            print(f"NOTE: session {s['session_id']} is still open ({_fmt_age(h)}) -- "
                  f"close it during wrap-up or log a maintenance step.")

    # Recent steps
    limit = args.boot_load_steps or read_config_int(db_dir, 'boot_load_steps', 10)
    steps = conn.execute(
        "SELECT step_id, ts, type, summary FROM steps "
        "ORDER BY ts DESC, CAST(substr(step_id, 6) AS INTEGER) DESC LIMIT ?",
        (limit,)
    ).fetchall()
    if steps:
        print(f"\nLast {len(steps)} steps:")
        for s in reversed(steps):
            print(f"  {s['step_id']} [{s['type']}] {s['summary']}")
    else:
        print("No steps found.")

    # Staleness signal
    last_step = _last_step_id(conn)
    if last_step:
        ts_row = conn.execute("SELECT ts FROM steps WHERE step_id = ?", (last_step,)).fetchone()
        h = _age_hours(ts_row['ts']) if ts_row else None
        print(f"\nLast step in DB: {last_step} ({_fmt_age(h)})")

    # Active tasks
    tasks = conn.execute(
        "SELECT task_id, status, summary, last_step_id FROM tasks "
        "WHERE status IN ('in_progress', 'pending')"
    ).fetchall()
    if tasks:
        print(f"\nActive tasks ({len(tasks)}):")
        for t in tasks:
            icon = '⏳' if t['status'] == 'in_progress' else '\U0001f4cb'
            print(f"  {icon} {t['task_id']} [{t['status']}] {t['summary']} "
                  f"(last_step: {t['last_step_id'] or 'none'})")
    else:
        print("\nNo active tasks.")

    # Artifacts
    artifacts = conn.execute("SELECT COUNT(*) as c FROM artifacts").fetchone()['c']
    if artifacts:
        print(f"\nArtifacts tracked: {artifacts}")

    # Journal hygiene — loud, because this is the failure mode that loses data
    jf = journal_findings(conn)
    if jf['stale'] or jf['cleared']:
        print("\nCRITICAL: a stale SQLite journal was found beside the database and "
              "neutralised:")
        for d in jf['stale'] + jf['cleared']:
            print(f"  {d}")
        print("-> Left alone it could have rolled the database back to an older state. "
              "Potential recovery data was quarantined in .stale-*.bak files. Check "
              "the step count below looks right, then log a maintenance step.")
    if jf['derived']:
        print("\nNOTE: rebuildable SQLite shared-memory state was removed:")
        for d in jf['derived']:
            print(f"  {d}")
        print("-> The -shm file contains no database content; no recovery backup is "
              "needed.")
    if jf['empty']:
        print("\nNOTE: empty SQLite sidecar state was removed: "
              + "; ".join(jf['empty']))
    if jf['failed']:
        print("\nCRITICAL: journal file(s) could not be cleared: "
              + "; ".join(jf['failed']))
    if jf['kept']:
        print(f"\nNOTE: a live SQLite journal is present ({jf['kept'][0]}). It is being "
              f"applied normally -- no action needed.")

    # Retrieval capabilities (v4)
    print(f"\n{capability_line(conn, args.db_path, db_dir)}")
    if _get_meta(conn, 'embed_setup_declined'):
        print("(embedding setup previously declined -- not offering again)")

    # INDEX trust is derived from durable projection metadata, never existence alone.
    if _index_schema_current(conn):
        freshness = projection_freshness(conn, args.db_path)
        if freshness['trusted']:
            print("\nINDEX pointers OK.")
            print('index_trusted: true')
        else:
            for reason in freshness['reasons']:
                print(f"\nWARNING: INDEX projection is stale: {reason}.")
            if getattr(args, '_index_repair_lock_busy', False):
                print('WARNING: INDEX repair lock is busy.')
            if getattr(args, '_index_repair_error', None):
                print(f"WARNING: INDEX repair failed: {args._index_repair_error}")
            print('WARNING: INDEX.md is not trusted; continue from durable DB output only.')
            print('index_trusted: false')
    else:
        print("\nWARNING: schema-6 INDEX projection state is unavailable; upgrade first.")
        print('WARNING: INDEX.md is not trusted; continue from durable DB output only.')
        print('index_trusted: false')

    # File drift (files changed outside logged steps, e.g. human edits)
    changed, missing = _file_drift(conn, args.db_path)
    if changed or missing:
        print("\nFile drift detected since last logged hashes:")
        for p in changed[:10]:
            print(f"  changed: {p}")
        for p in missing[:10]:
            print(f"  missing: {p}")
        if len(changed) + len(missing) > 20:
            print(f"  ... and {len(changed) + len(missing) - 20} more")
        print("-> Review and log a 'human_edit' step listing these files "
              "(that refreshes their hashes).")

    # Continuity is separate from durable history. Import pending emergency state and
    # surface an authoritative resume gate without loading the full checkpoint here.
    cfg = continuity_config(db_dir, warn=True)
    cpath = continuity_db_path(args.db_path)
    if cfg['enabled'] and os.path.exists(cpath):
        cconn, cpath, locked, _ = _continuity_open(args, write=True, create=False)
        if cconn is None:
            print("\nWARNING: continuity state is locked; run continuity_status shortly.")
        else:
            wrote_c = False
            try:
                imported, failed = import_pending_snapshots(cconn, conn, args)
                wrote_c = bool(imported)
                status = _continuity_status_payload(cconn, conn, args, cfg)
                print(f"\nContinuity: schema v{status.get('continuity_schema_version')} · "
                      f"adapter {status.get('adapter_mode')} · "
                      f"checkpoint {status.get('checkpoint_id') or 'none'} · "
                      f"generation {status.get('compaction_generation', 0)}")
                print(f"Tool gap: {status.get('tool_calls_since_checkpoint', 0)} · "
                      f"checkpoint_due={str(bool(status.get('checkpoint_due'))).lower()}")
                if imported:
                    print(f"Imported {len(imported)} pending emergency snapshot(s).")
                for name, error in failed:
                    print(f"WARNING: pending snapshot {name} was kept: {error}")
                if status.get('resume_required'):
                    print("RESUME REQUIRED: run 'resume' before reading broadly, editing, "
                          "or calling project tools.")
            finally:
                _continuity_close(cconn, cpath, locked, wrote_data=wrote_c)
    elif cfg['enabled'] and version == SCHEMA_VERSION:
        print("\nWARNING: v6 durable schema is present but continuity.sqlite is missing -- "
              "run the consent-gated upgrade repair.")
    elif not cfg['enabled']:
        print("\nContinuity: disabled in config; v5.5 durable behavior remains active.")

    print("\n[boot] Validation complete.")


def cmd_new_session(conn, args):
    """Create a new session."""
    now_utc = utc_now()
    now = datetime.now(timezone.utc)
    session_id = now.strftime('S-%Y%m%d-%H%M')

    existing = conn.execute(
        "SELECT session_id FROM sessions WHERE session_id = ?", (session_id,)
    ).fetchone()
    if existing:
        session_id = now.strftime('S-%Y%m%d-%H%M%S')

    conn.execute(
        "INSERT INTO sessions (session_id, start_ts) VALUES (?, ?)",
        (session_id, now_utc)
    )
    conn.commit()
    print(session_id)


def cmd_end_session(conn, args):
    """Close the current session."""
    now_utc = utc_now()
    row = conn.execute(
        "SELECT session_id FROM sessions WHERE end_ts IS NULL ORDER BY start_ts DESC LIMIT 1"
    ).fetchone()
    if not row:
        print("[end_session] No open session found.", file=sys.stderr)
        sys.exit(1)

    summary_path = getattr(args, 'summary_path', None)
    conn.execute(
        "UPDATE sessions SET end_ts = ?, summary_path = ? WHERE session_id = ?",
        (now_utc, summary_path, row['session_id'])
    )
    snapshot_path = getattr(args, 'snapshot_from_json', None)
    if snapshot_path:
        payload = _load_json_any(snapshot_path, 'snapshot JSON')
        bullets, as_of = _validate_snapshot(conn, payload)
        _store_index_snapshot(conn, bullets, as_of, source='curated')
    conn.commit()
    print(f"Closed session {row['session_id']} at {now_utc}")


def cmd_next_step(conn, args):
    print(_next_id(conn, 'steps', 'step_id', 'STEP-'))


def cmd_next_task(conn, args):
    print(_next_id(conn, 'tasks', 'task_id', 'TASK-'))


def cmd_next_decision(conn, args):
    print(_next_id(conn, 'decisions', 'decision_id', 'DEC-'))


def cmd_next_artifact(conn, args):
    print(_next_id(conn, 'artifacts', 'artifact_id', 'ART-'))


def cmd_add_step(conn, args):
    """Insert a new step (auto-assigned id, numeric-safe), index it, embed it."""
    db_dir = os.path.dirname(args.db_path)
    step_id = _next_id(conn, 'steps', 'step_id', 'STEP-')

    session = conn.execute(
        "SELECT session_id FROM sessions WHERE end_ts IS NULL ORDER BY start_ts DESC LIMIT 1"
    ).fetchone()
    if not session:
        print("[add_step] No open session. Run new_session first.", file=sys.stderr)
        sys.exit(1)

    tags = normalize_tags(getattr(args, 'tags', None))
    details = getattr(args, 'details', None)
    files = getattr(args, 'files', None)
    now_utc = utc_now()

    if _has_column(conn, 'steps', 'tags'):
        conn.execute("""
            INSERT INTO steps (step_id, ts, session_id, type, summary, details,
                               files_changed, related_task_id, related_decision_id, tags)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (step_id, now_utc, session['session_id'], args.type, args.summary,
              details, files, getattr(args, 'task', None),
              getattr(args, 'decision', None), tags))
    else:
        if tags:
            print("[tags] WARNING: this DB predates schema v4 -- tags not stored. "
                  "Run 'migrate'.", file=sys.stderr)
        conn.execute("""
            INSERT INTO steps (step_id, ts, session_id, type, summary, details,
                               files_changed, related_task_id, related_decision_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (step_id, now_utc, session['session_id'], args.type, args.summary,
              details, files, getattr(args, 'task', None),
              getattr(args, 'decision', None)))

    if getattr(args, 'task', None):
        conn.execute(
            "UPDATE tasks SET last_step_id = ?, updated_ts = ? WHERE task_id = ?",
            (step_id, now_utc, args.task)
        )

    if getattr(args, 'decision', None):
        conn.execute(
            "UPDATE decisions SET last_step_id = ?, updated_ts = ? WHERE decision_id = ?",
            (step_id, now_utc, args.decision)
        )

    # Track hashes of touched files (powers drift / human-edit detection)
    if files:
        tracked, untracked, ignored = _track_files(conn, files, args.db_path)
        if tracked:
            print(f"[files] hashed {tracked} file(s)", file=sys.stderr)
        if untracked:
            print(f"[files] untracked {untracked} deleted path(s)", file=sys.stderr)
        if ignored:
            print(f"[files] ignored {ignored} generated memory projection(s)",
                  file=sys.stderr)

    _fts_upsert(conn, 'steps', step_id, args.summary, details, tags, files)
    conn.commit()
    maybe_embed(conn, args.db_path, db_dir, 'steps', step_id, args.summary, details, tags)
    conn.commit()
    print(f"{step_id}")


def _upsert_record(conn, table, id_col, given_id, prefix, insert_sql, insert_vals,
                   update_sql, update_vals, label):
    """Shared create-or-update logic with auto-assigned ids."""
    rec_id = given_id or _next_id(conn, table, id_col, prefix)
    existing = conn.execute(
        f"SELECT {id_col} FROM {table} WHERE {id_col} = ?", (rec_id,)
    ).fetchone()
    if given_id and existing:
        conn.execute(update_sql, update_vals(rec_id))
        action = 'updated'
    elif given_id and not existing:
        # Explicit id that doesn't exist yet: create it (allows deliberate ids)
        conn.execute(insert_sql, insert_vals(rec_id))
        action = 'created'
    else:
        conn.execute(insert_sql, insert_vals(rec_id))
        action = 'created'
    conn.commit()
    return rec_id, action


def _tags_sql(conn, table, tags):
    """Return (col_fragment, value) pairs that are safe on pre-v4 DBs."""
    if _has_column(conn, table, 'tags'):
        return True, tags
    if tags:
        print(f"[tags] WARNING: {table} predates schema v4 -- tags not stored. "
              f"Run 'migrate'.", file=sys.stderr)
    return False, None


def cmd_upsert_task(conn, args):
    """Create (auto-id) or update a task."""
    db_dir = os.path.dirname(args.db_path)
    now_utc = utc_now()
    tags = normalize_tags(getattr(args, 'tags', None))
    has_tags, tags = _tags_sql(conn, 'tasks', tags)

    step_row = None
    if args.id:
        step_row = conn.execute(
            "SELECT step_id FROM steps WHERE related_task_id = ? "
            "ORDER BY CAST(substr(step_id, 6) AS INTEGER) DESC LIMIT 1",
            (args.id,)
        ).fetchone()
    last_step = step_row['step_id'] if step_row else None

    if has_tags:
        insert_sql = ("INSERT INTO tasks (task_id, status, summary, last_step_id, "
                      "updated_ts, tags) VALUES (?, ?, ?, ?, ?, ?)")
        insert_vals = lambda rid: (rid, args.status, args.summary, last_step, now_utc, tags)  # noqa: E731
        update_sql = ("UPDATE tasks SET status = ?, summary = ?, "
                      "last_step_id = COALESCE(?, last_step_id), updated_ts = ?, "
                      "tags = COALESCE(?, tags) WHERE task_id = ?")
        update_vals = lambda rid: (args.status, args.summary, last_step, now_utc, tags, rid)  # noqa: E731
    else:
        insert_sql = ("INSERT INTO tasks (task_id, status, summary, last_step_id, "
                      "updated_ts) VALUES (?, ?, ?, ?, ?)")
        insert_vals = lambda rid: (rid, args.status, args.summary, last_step, now_utc)  # noqa: E731
        update_sql = ("UPDATE tasks SET status = ?, summary = ?, "
                      "last_step_id = COALESCE(?, last_step_id), updated_ts = ? "
                      "WHERE task_id = ?")
        update_vals = lambda rid: (args.status, args.summary, last_step, now_utc, rid)  # noqa: E731

    rec_id, action = _upsert_record(
        conn, 'tasks', 'task_id', args.id, 'TASK-',
        insert_sql, insert_vals, update_sql, update_vals, 'Task'
    )
    eff_tags = _row_tags(conn, 'tasks', 'task_id', rec_id)
    if (getattr(args, 'index_visibility', None) is not None or
            getattr(args, 'index_group', None) is not None):
        _apply_index_policy(
            conn, 'task', rec_id, visibility=getattr(args, 'index_visibility', None),
            group_name=getattr(args, 'index_group', None),
        )
    _fts_upsert(conn, 'tasks', rec_id, args.summary, '', eff_tags, args.status)
    conn.commit()
    maybe_embed(conn, args.db_path, db_dir, 'tasks', rec_id, args.summary, '', eff_tags)
    conn.commit()
    print(f"Task {rec_id} {action} -> {args.status}")


def cmd_upsert_decision(conn, args):
    """Create (auto-id) or update a decision."""
    db_dir = os.path.dirname(args.db_path)
    now_utc = utc_now()
    rationale = getattr(args, 'rationale', None)
    tags = normalize_tags(getattr(args, 'tags', None))
    has_tags, tags = _tags_sql(conn, 'decisions', tags)

    step_row = None
    if args.id:
        step_row = conn.execute(
            "SELECT step_id FROM steps WHERE related_decision_id = ? "
            "ORDER BY CAST(substr(step_id, 6) AS INTEGER) DESC LIMIT 1",
            (args.id,)
        ).fetchone()
    last_step = step_row['step_id'] if step_row else None

    if has_tags:
        insert_sql = ("INSERT INTO decisions (decision_id, status, summary, rationale, "
                      "last_step_id, updated_ts, tags) VALUES (?, ?, ?, ?, ?, ?, ?)")
        insert_vals = lambda rid: (rid, args.status, args.summary, rationale,  # noqa: E731
                                   last_step, now_utc, tags)
        update_sql = ("UPDATE decisions SET status = ?, summary = ?, "
                      "rationale = COALESCE(?, rationale), "
                      "last_step_id = COALESCE(?, last_step_id), updated_ts = ?, "
                      "tags = COALESCE(?, tags) WHERE decision_id = ?")
        update_vals = lambda rid: (args.status, args.summary, rationale, last_step,  # noqa: E731
                                   now_utc, tags, rid)
    else:
        insert_sql = ("INSERT INTO decisions (decision_id, status, summary, rationale, "
                      "last_step_id, updated_ts) VALUES (?, ?, ?, ?, ?, ?)")
        insert_vals = lambda rid: (rid, args.status, args.summary, rationale,  # noqa: E731
                                   last_step, now_utc)
        update_sql = ("UPDATE decisions SET status = ?, summary = ?, "
                      "rationale = COALESCE(?, rationale), "
                      "last_step_id = COALESCE(?, last_step_id), updated_ts = ? "
                      "WHERE decision_id = ?")
        update_vals = lambda rid: (args.status, args.summary, rationale, last_step,  # noqa: E731
                                   now_utc, rid)

    rec_id, action = _upsert_record(
        conn, 'decisions', 'decision_id', args.id, 'DEC-',
        insert_sql, insert_vals, update_sql, update_vals, 'Decision'
    )
    eff_tags = _row_tags(conn, 'decisions', 'decision_id', rec_id)
    if (getattr(args, 'index_visibility', None) is not None or
            getattr(args, 'index_group', None) is not None):
        _apply_index_policy(
            conn, 'decision', rec_id,
            visibility=getattr(args, 'index_visibility', None),
            group_name=getattr(args, 'index_group', None),
        )
    eff_rationale = conn.execute(
        "SELECT rationale FROM decisions WHERE decision_id = ?", (rec_id,)
    ).fetchone()['rationale']
    _fts_upsert(conn, 'decisions', rec_id, args.summary, eff_rationale, eff_tags, args.status)
    conn.commit()
    maybe_embed(conn, args.db_path, db_dir, 'decisions', rec_id, args.summary,
                eff_rationale, eff_tags)
    conn.commit()
    print(f"Decision {rec_id} {action} -> {args.status}")


def cmd_upsert_artifact(conn, args):
    """Create (auto-id) or update an artifact."""
    db_dir = os.path.dirname(args.db_path)
    now_utc = utc_now()
    last_step_id = _last_step_id(conn)
    description = getattr(args, 'description', None)
    tags = normalize_tags(getattr(args, 'tags', None))
    has_tags, tags = _tags_sql(conn, 'artifacts', tags)

    if has_tags:
        insert_sql = ("INSERT INTO artifacts (artifact_id, path, description, "
                      "last_step_id, updated_ts, tags) VALUES (?, ?, ?, ?, ?, ?)")
        insert_vals = lambda rid: (rid, args.path, description, last_step_id, now_utc, tags)  # noqa: E731
        update_sql = ("UPDATE artifacts SET path = ?, "
                      "description = COALESCE(?, description), "
                      "last_step_id = COALESCE(?, last_step_id), updated_ts = ?, "
                      "tags = COALESCE(?, tags) WHERE artifact_id = ?")
        update_vals = lambda rid: (args.path, description, last_step_id, now_utc, tags, rid)  # noqa: E731
    else:
        insert_sql = ("INSERT INTO artifacts (artifact_id, path, description, "
                      "last_step_id, updated_ts) VALUES (?, ?, ?, ?, ?)")
        insert_vals = lambda rid: (rid, args.path, description, last_step_id, now_utc)  # noqa: E731
        update_sql = ("UPDATE artifacts SET path = ?, "
                      "description = COALESCE(?, description), "
                      "last_step_id = COALESCE(?, last_step_id), updated_ts = ? "
                      "WHERE artifact_id = ?")
        update_vals = lambda rid: (args.path, description, last_step_id, now_utc, rid)  # noqa: E731

    rec_id, action = _upsert_record(
        conn, 'artifacts', 'artifact_id', args.id, 'ART-',
        insert_sql, insert_vals, update_sql, update_vals, 'Artifact'
    )
    eff_tags = _row_tags(conn, 'artifacts', 'artifact_id', rec_id)
    if (getattr(args, 'index_visibility', None) is not None or
            getattr(args, 'index_group', None) is not None):
        _apply_index_policy(
            conn, 'artifact', rec_id,
            visibility=getattr(args, 'index_visibility', None),
            group_name=getattr(args, 'index_group', None),
        )
    eff_desc = conn.execute(
        "SELECT description FROM artifacts WHERE artifact_id = ?", (rec_id,)
    ).fetchone()['description']
    _fts_upsert(conn, 'artifacts', rec_id, eff_desc, '', eff_tags, args.path)
    conn.commit()
    maybe_embed(conn, args.db_path, db_dir, 'artifacts', rec_id, eff_desc, args.path, eff_tags)
    conn.commit()
    print(f"Artifact {rec_id} {action} -> {args.path}")


def _row_tags(conn, table, id_col, rec_id):
    if not _has_column(conn, table, 'tags'):
        return None
    row = conn.execute(f"SELECT tags FROM {table} WHERE {id_col} = ?", (rec_id,)).fetchone()
    return row['tags'] if row else None


# ── Search ─────────────────────────────────────────────────────────────────

_KIND_META = {
    'steps': ('steps', 'step_id'),
    'tasks': ('tasks', 'task_id'),
    'decisions': ('decisions', 'decision_id'),
    'artifacts': ('artifacts', 'artifact_id'),
}


def _fetch_by_ids(conn, kind, ids):
    """Fetch full rows for a list of ids, preserving the given order."""
    if not ids:
        return []
    table, id_col = _KIND_META[kind]
    placeholders = ','.join('?' * len(ids))
    rows = conn.execute(
        f"SELECT * FROM {table} WHERE {id_col} IN ({placeholders})", ids
    ).fetchall()
    by_id = {r[id_col]: r for r in rows}
    return [by_id[i] for i in ids if i in by_id]


def _print_steps(rows):
    print(f"Steps ({len(rows)}):")
    for r in rows:
        rel = ''
        if r['related_task_id']:
            rel += f" [{r['related_task_id']}]"
        if r['related_decision_id']:
            rel += f" [{r['related_decision_id']}]"
        print(f"  {r['step_id']} {r['ts']} [{r['type']}]{rel} {r['summary']}")


def _print_tasks(rows):
    print(f"Tasks ({len(rows)}):")
    for r in rows:
        print(f"  {r['task_id']} [{r['status']}] {r['summary']} "
              f"(last_step: {r['last_step_id'] or 'none'})")


def _print_decisions(rows):
    print(f"Decisions ({len(rows)}):")
    for r in rows:
        why = f" -- {r['rationale']}" if r['rationale'] else ''
        print(f"  {r['decision_id']} [{r['status']}] {r['summary']}{why}")


def _print_artifacts(rows):
    print(f"Artifacts ({len(rows)}):")
    for r in rows:
        desc = f" -- {r['description']}" if r['description'] else ''
        print(f"  {r['artifact_id']} `{r['path']}`{desc}")


_PRINTERS = {'steps': _print_steps, 'tasks': _print_tasks,
             'decisions': _print_decisions, 'artifacts': _print_artifacts}


def _search_like(conn, query, scope, limit):
    """v3 behaviour, kept as tier 0 / last resort. Returns total match count."""
    q = f"%{query}%"
    total = 0
    if scope in ('all', 'steps'):
        rows = conn.execute("""
            SELECT * FROM steps
            WHERE summary LIKE ? OR details LIKE ? OR files_changed LIKE ?
            ORDER BY CAST(substr(step_id, 6) AS INTEGER) DESC LIMIT ?
        """, (q, q, q, limit)).fetchall()
        if rows:
            _print_steps(rows)
            total += len(rows)
    if scope in ('all', 'tasks'):
        rows = conn.execute("""
            SELECT * FROM tasks WHERE summary LIKE ?
            ORDER BY updated_ts DESC LIMIT ?
        """, (q, limit)).fetchall()
        if rows:
            _print_tasks(rows)
            total += len(rows)
    if scope in ('all', 'decisions'):
        rows = conn.execute("""
            SELECT * FROM decisions WHERE summary LIKE ? OR rationale LIKE ?
            ORDER BY updated_ts DESC LIMIT ?
        """, (q, q, limit)).fetchall()
        if rows:
            _print_decisions(rows)
            total += len(rows)
    if scope in ('all', 'artifacts'):
        rows = conn.execute("""
            SELECT * FROM artifacts WHERE path LIKE ? OR description LIKE ?
            ORDER BY updated_ts DESC LIMIT ?
        """, (q, q, limit)).fetchall()
        if rows:
            _print_artifacts(rows)
            total += len(rows)
    return total


def cmd_search(conn, args):
    """Hybrid ranked search across the whole memory. Never fails; always degrades."""
    db_dir = os.path.dirname(args.db_path)
    query, scope, limit = args.query, args.scope, args.limit
    tier = getattr(args, 'tier', 'auto') or 'auto'
    pool = max(limit * 4, 40)

    ferried = None
    qv_path = getattr(args, 'query_vector', None)
    if qv_path:
        ferried = read_ferry(qv_path)
        if ferried['query'] is None:
            print(f"[ferry] {qv_path} has no \"query\" vector.", file=sys.stderr)
            sys.exit(6)

    fts_hits = vec_hits = None
    used = []

    if tier in ('auto', 'fts'):
        fts_hits = fts_search(conn, query, pool)
        if fts_hits is not None:
            used.append('fts')
    if tier in ('auto', 'vector'):
        vec_hits = vector_search(conn, args.db_path, db_dir, query, pool, ferried=ferried)
        if vec_hits is not None:
            used.append('vector[ferried]' if ferried else 'vector')
        elif tier == 'vector':
            # Explicit vector request but tier 2 is unavailable: degrade to FTS (§3).
            fts_hits = fts_search(conn, query, pool)
            if fts_hits is not None:
                used.append('fts')

    ranked_lists = [lst for lst in (fts_hits, vec_hits) if lst]
    if not used or (tier == 'like'):
        print(f"[search] tier 0 (LIKE) for '{query}'")
        if _search_like(conn, query, scope, limit) == 0:
            print(f"No matches for '{query}'.")
        return

    merged = rrf_merge(ranked_lists) if len(ranked_lists) > 1 else (
        ranked_lists[0] if ranked_lists else []
    )

    header_tier = '2' if any(u.startswith('vector') for u in used) else '1'
    fusion = f" + RRF k={RRF_K}" if len(ranked_lists) > 1 else ''
    print(f"[search] tier {header_tier} ({'+'.join(used)}{fusion}) for '{query}'")

    grouped = {k: [] for k in FTS_KINDS}
    for kind, ref_id in merged:
        if kind in grouped and len(grouped[kind]) < limit:
            grouped[kind].append(ref_id)

    total = 0
    for kind in FTS_KINDS:
        if scope not in ('all', kind):
            continue
        rows = _fetch_by_ids(conn, kind, grouped[kind])
        if rows:
            _PRINTERS[kind](rows)
            total += len(rows)

    if total == 0:
        # Ranked tiers found nothing: fall back to substring matching before giving up.
        print("[search] no ranked hits -- falling back to tier 0 (LIKE)")
        if _search_like(conn, query, scope, limit) == 0:
            print(f"No matches for '{query}'.")


# ── Maintenance commands ───────────────────────────────────────────────────

def cmd_reindex_fts(conn, args):
    """Rebuild mem_fts from the base tables."""
    if not _ensure_fts(conn):
        print("[reindex_fts] FTS5 is not available in this Python's sqlite3 -- "
              "staying at tier 0 (LIKE).", file=sys.stderr)
        sys.exit(3)
    conn.execute("DELETE FROM mem_fts")
    n = 0
    for kind in FTS_KINDS:
        for r in _fts_rows_for(conn, kind):
            conn.execute(
                "INSERT INTO mem_fts (kind, ref_id, summary, details, tags, extra) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (kind, r['rid'], r['summary'] or '', r['details'] or '',
                 r['tags'] or '', r['extra'] or '')
            )
            n += 1
            if n % 500 == 0:
                _checkpoint(conn)
    conn.commit()
    print(f"Reindexed {n} row(s) into mem_fts.")


def cmd_probe_embeddings(conn, args):
    """Probe the embedding endpoint and cache the result."""
    db_dir = os.path.dirname(args.db_path)
    cfg = embed_config(db_dir)
    if cfg['mode'] == 'off' and not getattr(args, 'force', False):
        print("embeddings.mode = off -- tier 2 disabled by config. "
              "(Use --force to probe anyway.)")
        return
    result = probe_endpoint(cfg['endpoint'], cfg['model'])
    probe_cache_set(conn, args.db_path, result)
    conn.commit()
    print(f"endpoint: {cfg['endpoint']}")
    print(f"model: {cfg['model']}")
    print(f"mode: {cfg['mode']}")
    print(f"reachable: {result['reachable']}")
    print(f"model_present: {result['model_present']}")
    print(f"dim: {result['dim'] if result['dim'] else '(unknown)'}")
    if result['models']:
        print(f"models available: {', '.join(result['models'][:12])}")
    if result['reachable'] and result['model_present']:
        print("tier 2 available")
    else:
        reason = result.get('error') or 'model not pulled'
        print(f"tier 2 unavailable ({reason}) -- running at tier 1 (FTS5 + tags)")
        if cfg['mode'] == 'required':
            print("[embeddings] ERROR: embeddings.mode = required, but tier 2 is not "
                  "usable. See references/SETUP-EMBEDDINGS.md.", file=sys.stderr)
            sys.exit(4)


def cmd_reindex_embeddings(conn, args):
    """Backfill vectors for rows lacking one for the configured model."""
    db_dir = os.path.dirname(args.db_path)
    cfg = embed_config(db_dir)
    if cfg['mode'] == 'off':
        print("embeddings.mode = off -- nothing to do.")
        return
    ok, info = embed_ready(conn, args.db_path, cfg)
    if not ok:
        print(f"[reindex_embeddings] endpoint {cfg['endpoint']} not usable "
              f"({info.get('error') or 'model not present'}). See "
              f"references/SETUP-EMBEDDINGS.md.", file=sys.stderr)
        sys.exit(4)

    pending = []
    for kind in FTS_KINDS:
        for r in _fts_rows_for(conn, kind):
            pending.append((kind, r['rid'], _embed_text_for(
                kind, r['summary'], r['details'], r['tags'])))

    have = {(r['kind'], r['ref_id']) for r in conn.execute(
        "SELECT kind, ref_id FROM embeddings WHERE model = ?", (cfg['model'],)
    ).fetchall()}
    todo = [p for p in pending if (p[0], p[1]) not in have and p[2].strip()]

    if not todo:
        print(f"All {len(pending)} row(s) already embedded with {cfg['model']}. "
              f"Nothing to do.")
        return

    print(f"Embedding {len(todo)} row(s) with {cfg['model']} "
          f"({len(pending) - len(todo)} already done)...")
    done = 0
    batch = max(1, int(getattr(args, 'batch', 16) or 16))
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        vecs = embed_texts([c[2] for c in chunk], cfg['endpoint'], cfg['model'])
        if not vecs:
            _checkpoint(conn)
            print(f"[reindex_embeddings] embed call failed after {done} row(s); "
                  f"progress saved. Re-run to resume.", file=sys.stderr)
            sys.exit(4)
        for (kind, rid, _), v in zip(chunk, vecs):
            store_vector(conn, kind, rid, cfg['model'], v)
            done += 1
        if done % 50 < batch:
            _checkpoint(conn)
            print(f"  ... {done}/{len(todo)}")
    conn.commit()
    print(f"Embedded {done} row(s). Total vectors for {cfg['model']}: "
          f"{conn.execute('SELECT COUNT(*) AS c FROM embeddings WHERE model = ?', (cfg['model'],)).fetchone()['c']}")


def cmd_pending_vectors(conn, args):
    """Ferry step 1: print JSON describing the rows that still need a vector.

    The `text` field is built exactly as the local embed path would build it, so a
    ferried vector is interchangeable with one produced by reindex_embeddings.
    """
    db_dir = os.path.dirname(args.db_path)
    cfg = embed_config(db_dir)
    model = getattr(args, 'model', None) or cfg['model']

    have = set()
    if _has_table(conn, 'embeddings'):
        have = {(r['kind'], r['ref_id']) for r in conn.execute(
            "SELECT kind, ref_id FROM embeddings WHERE model = ?", (model,)).fetchall()}

    items, total = [], 0
    for kind in FTS_KINDS:
        for r in _fts_rows_for(conn, kind):
            text = _embed_text_for(kind, r['summary'], r['details'], r['tags'])
            if not text.strip():
                continue
            total += 1
            if (kind, r['rid']) in have:
                continue
            items.append({'kind': kind, 'ref_id': r['rid'], 'text': text})

    pending = len(items)
    limit = getattr(args, 'limit', None)
    truncated = bool(limit) and pending > limit
    if truncated:
        items = items[:limit]

    print(json.dumps({
        'model': model,
        'endpoint_hint': cfg['endpoint'],
        'total_rows': total,
        'already_embedded': total - pending,
        'pending': pending,
        'returned': len(items),
        'truncated': truncated,
        'items': items,
    }, indent=2))


def cmd_store_vectors(conn, args):
    """Ferry step 3: store vectors handed over as JSON, then remove the ferry file."""
    path = args.from_json
    payload = read_ferry(path)
    if not payload['items']:
        print(f"[ferry] {path} carries no \"items\" to store.", file=sys.stderr)
        sys.exit(6)

    known = {}
    for kind in FTS_KINDS:
        table, id_col = _KIND_META[kind]
        known[kind] = {r[0] for r in conn.execute(f"SELECT {id_col} FROM {table}").fetchall()}

    stored, skipped = 0, []
    for it in payload['items']:
        if it['ref_id'] not in known.get(it['kind'], set()):
            skipped.append(f"{it['kind']}/{it['ref_id']}")
            continue
        store_vector(conn, it['kind'], it['ref_id'], payload['model'], it['vector'])
        stored += 1
    conn.commit()

    for s in skipped:
        print(f"[ferry] skipped unknown row {s}", file=sys.stderr)

    if getattr(args, 'keep', False):
        print(f"Stored {stored} vector(s) for {payload['model']} "
              f"(dim {payload['dim']}). Kept {path}.")
    else:
        try:
            os.remove(path)
            removed = f"Removed {path}."
        except OSError as e:
            removed = f"WARNING: could not remove {path}: {e}"
        print(f"Stored {stored} vector(s) for {payload['model']} "
              f"(dim {payload['dim']}). {removed}")
    if skipped:
        print(f"{len(skipped)} row(s) skipped because they are not in the DB.")


def cmd_close_orphans(conn, args):
    """Close every open session except the most recent one.

    Old folders routinely arrive with a pile of these: a chat ends without a wrap-up,
    the session row stays open, and healthcheck flags it forever. Each is closed at its
    own last step's timestamp, so the history stays honest rather than all collapsing
    onto today's date.
    """
    open_sessions = conn.execute(
        "SELECT session_id, start_ts FROM sessions WHERE end_ts IS NULL "
        "ORDER BY start_ts DESC"
    ).fetchall()

    if not open_sessions:
        print("No open sessions. Nothing to do.")
        return
    if len(open_sessions) == 1:
        print(f"Only one open session ({open_sessions[0]['session_id']}) -- that is the "
              f"current one. Nothing to do.")
        return

    keep = open_sessions[0]['session_id']
    closed = 0
    for s in open_sessions[1:]:
        row = conn.execute(
            "SELECT ts FROM steps WHERE session_id = ? "
            "ORDER BY ts DESC, CAST(substr(step_id, 6) AS INTEGER) DESC LIMIT 1",
            (s['session_id'],)
        ).fetchone()
        end_ts = row['ts'] if row else s['start_ts']
        note = '' if row else ' (no steps -- used its start time)'
        conn.execute("UPDATE sessions SET end_ts = ? WHERE session_id = ?",
                     (end_ts, s['session_id']))
        print(f"  closed {s['session_id']} at {end_ts}{note}")
        closed += 1

    conn.commit()
    print(f"Closed {closed} orphaned session(s). Still open: {keep} (the current one).")
    print("-> Log a 'maintenance' step noting this cleanup.")


def cmd_check_files(conn, args):
    """Report drift between tracked file hashes and current file contents."""
    changed, missing = _file_drift(conn, args.db_path)
    tracked = sum(
        1 for r in conn.execute("SELECT path FROM files").fetchall()
        if not _is_memory_projection(r['path'], args.db_path)
    )
    print(f"Tracked files: {tracked}")
    if not changed and not missing:
        print("No drift -- all tracked files match their last logged hashes.")
        return
    for p in changed:
        print(f"  changed: {p}")
    for p in missing:
        print(f"  missing: {p}")
    print("-> Log a 'human_edit' step listing these files to acknowledge the changes "
          "(that refreshes their hashes).")


_SNAPSHOT_PLACEHOLDERS = (
    'rebuilt from db', 'update with current project state', '(none)',
)


def _snapshot_is_placeholder(value):
    lowered = _one_line_text(value).lower()
    return any(phrase in lowered for phrase in _SNAPSHOT_PLACEHOLDERS)


def _validate_snapshot(conn, payload):
    if isinstance(payload, list):
        bullets = payload
        as_of = None
    elif isinstance(payload, dict):
        bullets = payload.get('bullets')
        as_of = payload.get('as_of_step_id')
    else:
        raise ValueError('snapshot JSON must be an array or an object with bullets')
    if not isinstance(bullets, list) or not 1 <= len(bullets) <= INDEX_SNAPSHOT_MAX_BULLETS:
        raise ValueError(f'snapshot must contain 1 through {INDEX_SNAPSHOT_MAX_BULLETS} bullets')
    clean = []
    for value in bullets:
        if not isinstance(value, str):
            raise ValueError('every snapshot bullet must be a string')
        text = _truncate_index_text(value, INDEX_SNAPSHOT_BULLET_MAX_CHARS)
        if not text or _snapshot_is_placeholder(text):
            raise ValueError('snapshot contains a placeholder or empty bullet')
        clean.append(text)
    if as_of:
        if not conn.execute('SELECT 1 FROM steps WHERE step_id = ?', (as_of,)).fetchone():
            raise ValueError(f'snapshot as_of_step_id does not exist: {as_of}')
    else:
        as_of = _last_step_id(conn)
    return clean, as_of


def _store_index_snapshot(conn, bullets, as_of, source='curated'):
    conn.execute(
        """INSERT INTO index_snapshot
             (singleton, bullets_json, source, as_of_step_id, updated_ts)
           VALUES (1, ?, ?, ?, ?)
           ON CONFLICT(singleton) DO UPDATE SET
             bullets_json = excluded.bullets_json,
             source = excluded.source,
             as_of_step_id = excluded.as_of_step_id,
             updated_ts = excluded.updated_ts""",
        (json.dumps(bullets, ensure_ascii=False), source, as_of, utc_now()),
    )


def _load_json_any(path, label):
    try:
        with open(path, encoding='utf-8') as handle:
            return json.load(handle)
    except OSError as error:
        raise ValueError(f'{label}: cannot read {path}: {error}') from error
    except ValueError as error:
        raise ValueError(f'{label}: invalid JSON in {path}: {error}') from error


def _migrate_existing_index_snapshot(conn, db_path):
    if conn.execute('SELECT 1 FROM index_snapshot WHERE singleton = 1').fetchone():
        return False
    path = os.path.join(os.path.dirname(db_path), 'INDEX.md')
    try:
        with open(path, encoding='utf-8') as handle:
            text = handle.read()
    except OSError:
        return False
    match = re.search(
        r'^## State Snapshot\s*$\n(.*?)(?=^##\s|\Z)', text,
        re.MULTILINE | re.DOTALL,
    )
    if not match:
        return False
    bullets = []
    for line in match.group(1).splitlines():
        bullet = re.match(r'^\s*[-+*]\s+(.*)$', line)
        if not bullet:
            continue
        value = _truncate_index_text(bullet.group(1), INDEX_SNAPSHOT_BULLET_MAX_CHARS)
        if value and not _snapshot_is_placeholder(value):
            bullets.append(value)
        if len(bullets) >= INDEX_SNAPSHOT_MAX_BULLETS:
            break
    if not bullets:
        return False
    latest = _index_latest_section(text) or ''
    latest_step = re.search(
        r'^\s*[-*]?\s*last_step:\s*(STEP-\d+)\s*$', latest, re.MULTILINE
    )
    as_of = latest_step.group(1) if latest_step else None
    if not as_of or not conn.execute(
        'SELECT 1 FROM steps WHERE step_id = ?', (as_of,)
    ).fetchone():
        as_of = None
    _store_index_snapshot(conn, bullets, as_of, source='migrated')
    return True


def cmd_set_index_snapshot(conn, args):
    if getattr(args, 'clear', False):
        conn.execute('DELETE FROM index_snapshot WHERE singleton = 1')
        conn.commit()
        print('INDEX State Snapshot cleared; generated fallback is active.')
        return
    payload = _load_json_any(args.from_json, 'snapshot JSON')
    bullets, as_of = _validate_snapshot(conn, payload)
    _store_index_snapshot(conn, bullets, as_of, source='curated')
    conn.commit()
    print(f'INDEX State Snapshot stored: {len(bullets)} bullet(s), as_of {as_of or "none"}.')


def _entity_table(kind):
    return {
        'task': ('tasks', 'task_id'),
        'decision': ('decisions', 'decision_id'),
        'artifact': ('artifacts', 'artifact_id'),
    }[kind]


def _apply_index_policy(conn, kind, ref_id, visibility=None, group_name=None,
                        clear_group=False):
    table, column = _entity_table(kind)
    if not conn.execute(f'SELECT 1 FROM {table} WHERE {column} = ?', (ref_id,)).fetchone():
        raise ValueError(f'{kind} does not exist: {ref_id}')
    row = conn.execute(
        'SELECT visibility, group_name FROM index_item_policy '
        'WHERE kind = ? AND ref_id = ?', (kind, ref_id)
    ).fetchone()
    effective_visibility = visibility or (row['visibility'] if row else 'auto')
    effective_group = row['group_name'] if row else None
    if clear_group:
        effective_group = None
    elif group_name is not None:
        effective_group = _sanitize_index_group(group_name)
    if effective_visibility == 'auto' and not effective_group:
        conn.execute(
            'DELETE FROM index_item_policy WHERE kind = ? AND ref_id = ?',
            (kind, ref_id),
        )
        return 'deleted'
    conn.execute(
        """INSERT INTO index_item_policy
             (kind, ref_id, visibility, group_name, updated_ts)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(kind, ref_id) DO UPDATE SET
             visibility = excluded.visibility,
             group_name = excluded.group_name,
             updated_ts = excluded.updated_ts""",
        (kind, ref_id, effective_visibility, effective_group, utc_now()),
    )
    return 'stored'


def cmd_set_index_policy(conn, args):
    if (getattr(args, 'visibility', None) is None and
            getattr(args, 'group', None) is None and
            not getattr(args, 'clear_group', False)):
        print('[set_index_policy] at least one mutating option is required.',
              file=sys.stderr)
        sys.exit(2)
    action = _apply_index_policy(
        conn, args.kind, args.id, visibility=getattr(args, 'visibility', None),
        group_name=getattr(args, 'group', None),
        clear_group=getattr(args, 'clear_group', False),
    )
    conn.commit()
    print(f'INDEX policy {action}: {args.kind} {args.id}.')


def cmd_refresh_index(conn, args):
    try:
        args._projection_result = refresh_index_projection(
            conn, args, force=getattr(args, 'force', False),
            quiet=getattr(args, 'quiet', False),
        )
    except ProjectionRefreshError as error:
        print(f'[projection] ERROR: {error}', file=sys.stderr)
        raise


def cmd_rebuild_index(conn, args):
    """Render an INDEX v2 preview without changing durable or filesystem state."""
    print('[rebuild_index] NOTICE: preview only; use refresh_index to write atomically.',
          file=sys.stderr)
    print(render_index_projection(conn, args.db_path)['text'], end='')


def _normalized_host(value):
    host = str(value or '').strip().lower()
    aliases = {'claude': 'claude-code', 'claude_code': 'claude-code'}
    return aliases.get(host, host)


def _heartbeat_key(host):
    return 'adapter_heartbeat:' + _normalized_host(host)


def _heartbeat_payloads(cconn):
    if cconn is None:
        return []
    rows = cconn.execute(
        "SELECT key, value FROM continuity_meta WHERE key LIKE 'adapter_heartbeat:%'"
    ).fetchall()
    payloads = []
    for row in rows:
        try:
            value = json.loads(row['value'])
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            payloads.append(value)
    return payloads


def _effective_adapter_state(cconn=None, args=None):
    """Resolve environment, persisted heartbeat, Cowork and shell fallbacks once."""
    explicit = os.environ.get('PROJECT_MEMORY_ADAPTER_MODE')
    requested_host = _normalized_host(
        (getattr(args, 'host', None) if args else None) or
        os.environ.get('PROJECT_MEMORY_HOST', '')
    )
    if explicit in ('native-hooks', 'portable-policy', 'shell-only'):
        raw = os.environ.get('PROJECT_MEMORY_HOOK_CAPABILITIES', '')
        capabilities = [x.strip() for x in raw.split(',') if x.strip()]
        return {
            'adapter_mode': explicit,
            'hook_capabilities': capabilities if explicit == 'native-hooks' else [],
            'hook_capabilities_source': 'environment',
            'hook_last_seen_ts': utc_now() if explicit == 'native-hooks' else None,
            'hook_last_event': None,
            'hook_heartbeat_fresh': explicit == 'native-hooks',
            'hook_heartbeat_age_seconds': 0 if explicit == 'native-hooks' else None,
        }

    heartbeats = _heartbeat_payloads(cconn)
    if requested_host:
        heartbeats = [
            item for item in heartbeats
            if _normalized_host(item.get('host')) == requested_host
        ]
    heartbeats.sort(key=lambda item: str(item.get('last_seen_ts') or ''), reverse=True)
    heartbeat = heartbeats[0] if heartbeats else None
    if heartbeat:
        age_hours = _age_hours(heartbeat.get('last_seen_ts'))
        age_seconds = None if age_hours is None else max(0, round(age_hours * 3600, 3))
        fresh = age_seconds is not None and age_seconds <= HOOK_HEARTBEAT_FRESH_SECONDS
        fallback = ('portable-policy' if requested_host in ('cowork', 'claude-cowork')
                    else 'shell-only')
        capabilities = heartbeat.get('capabilities')
        if not isinstance(capabilities, list):
            capabilities = []
        return {
            'adapter_mode': 'native-hooks' if fresh else fallback,
            'hook_capabilities': capabilities if fresh else [],
            'hook_capabilities_source': 'heartbeat',
            'hook_last_seen_ts': heartbeat.get('last_seen_ts'),
            'hook_last_event': heartbeat.get('hook_event_name'),
            'hook_heartbeat_fresh': bool(fresh),
            'hook_heartbeat_age_seconds': age_seconds,
        }

    fallback = ('portable-policy' if requested_host in ('cowork', 'claude-cowork')
                else 'shell-only')
    return {
        'adapter_mode': fallback,
        'hook_capabilities': [],
        'hook_capabilities_source': 'none',
        'hook_last_seen_ts': None,
        'hook_last_event': None,
        'hook_heartbeat_fresh': False,
        'hook_heartbeat_age_seconds': None,
    }


def _adapter_mode(args=None, cconn=None):
    return _effective_adapter_state(cconn, args)['adapter_mode']


def _hook_capabilities(cconn=None, args=None):
    return _effective_adapter_state(cconn, args)['hook_capabilities']


def cmd_adapter_heartbeat(conn, args):
    """Internal native-hook heartbeat; never exposed as a public MCP tool."""
    host = _normalized_host(getattr(args, 'host', None))
    if host not in ('codex', 'claude-code'):
        print(json.dumps({'ok': True, 'recorded': False, 'reason': 'unsupported host'}))
        return
    capabilities = [
        item.strip() for item in str(getattr(args, 'capabilities', '') or '').split(',')
        if item.strip()
    ]
    cconn, cpath, locked, cfg = _continuity_open(args, write=True, create=True)
    if not cfg['enabled'] or cconn is None:
        print(json.dumps({'ok': False, 'fail_open': True, 'recorded': False}))
        return
    wrote = False
    try:
        key, agent_id, _ = _ensure_host_and_agent(cconn, conn, args)
        payload = redact_value({
            'host': host,
            'adapter_mode': 'native-hooks',
            'capabilities': capabilities,
            'hook_event_name': getattr(args, 'hook_event', None),
            'host_session_id': getattr(args, 'host_session_id', None),
            'host_session_key': key,
            'agent_id': agent_id,
            'skill_version': SKILL_VERSION,
            'last_seen_ts': utc_now(),
        })
        _cmeta_set(cconn, _heartbeat_key(host), canonical_json(payload))
        cconn.commit()
        wrote = True
        print(json.dumps({'ok': True, 'recorded': True, **payload}, sort_keys=True))
    finally:
        _continuity_close(cconn, cpath, locked, wrote_data=wrote)


def cmd_checkpoint(conn, args):
    """Create or deduplicate a redacted semantic checkpoint."""
    try:
        payload = _validate_checkpoint_payload(
            _read_json_file(args.from_json, 'checkpoint'), args.db_path
        )
    except ValueError as e:
        print(f'[checkpoint] {e}', file=sys.stderr)
        sys.exit(6)

    cconn, cpath, locked, cfg = _continuity_open(args, write=True, create=True)
    if not cfg['enabled']:
        print(json.dumps({'ok': True, 'enabled': False,
                          'message': 'Continuity is disabled; no checkpoint was written.'}))
        return
    if cconn is None:
        print('[checkpoint] continuity database is locked; retry shortly.', file=sys.stderr)
        sys.exit(2)
    wrote = False
    try:
        key, agent_id, agent_type = _ensure_host_and_agent(cconn, conn, args)
        state = cconn.execute(
            'SELECT * FROM agent_state WHERE host_session_key = ? AND agent_id = ?',
            (key, agent_id)
        ).fetchone()
        idem = getattr(args, 'idempotency_key', None)
        existing = None
        if idem:
            existing = cconn.execute(
                'SELECT * FROM checkpoints WHERE idempotency_key = ?', (idem,)
            ).fetchone()
        digest = payload_hash(payload)
        latest = cconn.execute(
            """SELECT * FROM checkpoints WHERE host_session_key = ? AND agent_id = ?
               ORDER BY CAST(substr(checkpoint_id, 4) AS INTEGER) DESC LIMIT 1""",
            (key, agent_id)
        ).fetchone()
        dedup = False
        if existing:
            if existing['payload_sha256'] != digest:
                print('[checkpoint] idempotency key already belongs to a different '
                      'checkpoint payload; refusing ambiguous reuse.', file=sys.stderr)
                sys.exit(6)
            row = existing
            dedup = True
        elif latest and latest['payload_sha256'] == digest:
            cconn.execute(
                'UPDATE checkpoints SET updated_ts = ? WHERE checkpoint_id = ?',
                (utc_now(), latest['checkpoint_id'])
            )
            row = latest
            dedup = True
        else:
            cp_id = _next_continuity_id(cconn, 'checkpoints', 'checkpoint_id', 'CP-')
            now = utc_now()
            if latest and latest['status'] == 'active':
                cconn.execute(
                    "UPDATE checkpoints SET status = 'superseded', updated_ts = ? "
                    "WHERE checkpoint_id = ?", (now, latest['checkpoint_id'])
                )
            cconn.execute(
                """INSERT INTO checkpoints
                   (checkpoint_id, host_session_key, agent_id, parent_checkpoint_id,
                    generation, trigger, status, payload_json, payload_sha256,
                    last_durable_step_id, created_ts, updated_ts, idempotency_key)
                   VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)""",
                (cp_id, key, agent_id, latest['checkpoint_id'] if latest else None,
                 state['compaction_generation'], args.trigger,
                 canonical_json(payload), digest, _last_step_id(conn), now, now, idem)
            )
            row = cconn.execute(
                'SELECT * FROM checkpoints WHERE checkpoint_id = ?', (cp_id,)
            ).fetchone()

        clear_resume = bool(
            state['resume_required'] and
            state['resume_read_generation'] is not None and
            int(state['resume_read_generation']) == int(state['compaction_generation']) and
            args.trigger not in ('pre_compact', 'post_compact')
        )
        cconn.execute(
            """UPDATE agent_state SET last_checkpoint_id = ?,
               last_durable_step_id = ?, tool_calls_since_checkpoint = 0,
               checkpoint_due = 0,
               resume_required = CASE WHEN ? THEN 0 ELSE resume_required END,
               recovered_generation = CASE WHEN ? THEN compaction_generation
                                            ELSE recovered_generation END,
               updated_ts = ? WHERE host_session_key = ? AND agent_id = ?""",
            (row['checkpoint_id'], _last_step_id(conn), int(clear_resume),
             int(clear_resume), utc_now(), key, agent_id)
        )
        resume_required = False if clear_resume else bool(state['resume_required'])
        cconn.commit()
        _refresh_agent_projections_warn(
            conn, cconn, args.db_path, key, agent_id, cfg
        )
        cconn.commit()
        wrote = True
        print(json.dumps({
            'ok': True, 'checkpoint_id': row['checkpoint_id'], 'deduplicated': dedup,
            'payload_sha256': digest, 'host_session_key': key, 'agent_id': agent_id,
            'agent_type': agent_type, 'generation': state['compaction_generation'],
            'resume_required': resume_required,
            'warnings': cfg.get('_warnings') or [],
        }, sort_keys=True))
    finally:
        _continuity_close(cconn, cpath, locked, wrote_data=wrote)


def cmd_continuity_tick(conn, args):
    """Internal adapter command: increment the semantic-gap counter."""
    cconn, cpath, locked, cfg = _continuity_open(args, write=True, create=False)
    if not cfg['enabled'] or cconn is None:
        print(json.dumps({'ok': True, 'active': False,
                          'reason': 'disabled or continuity plane not initialised'}))
        return
    wrote = False
    try:
        key, agent_id, _ = _ensure_host_and_agent(cconn, conn, args)
        raw_count = getattr(args, 'count', 1)
        count = max(0, int(1 if raw_count is None else raw_count))
        limit = cfg['max_tool_calls_without_checkpoint']
        cconn.execute(
            """UPDATE agent_state SET
               tool_calls_since_checkpoint = tool_calls_since_checkpoint + ?,
               checkpoint_due = CASE WHEN tool_calls_since_checkpoint + ? >= ?
                                     THEN 1 ELSE checkpoint_due END,
               updated_ts = ? WHERE host_session_key = ? AND agent_id = ?""",
            (count, count, limit, utc_now(), key, agent_id)
        )
        if getattr(args, 'hook_failure', False):
            _cmeta_set(
                cconn, 'hook_failure_count',
                int(_cmeta_get(cconn, 'hook_failure_count') or 0) + 1
            )
        state = cconn.execute(
            'SELECT * FROM agent_state WHERE host_session_key = ? AND agent_id = ?',
            (key, agent_id)
        ).fetchone()
        cconn.commit()
        wrote = True
        print(json.dumps({
            'ok': True, 'active': True, 'host_session_key': key,
            'agent_id': agent_id,
            'tool_calls_since_checkpoint': state['tool_calls_since_checkpoint'],
            'checkpoint_due': bool(state['checkpoint_due']), 'limit': limit,
            'resume_required': bool(state['resume_required']),
            'hook_failure_count': int(_cmeta_get(cconn, 'hook_failure_count') or 0),
        }, sort_keys=True))
    finally:
        _continuity_close(cconn, cpath, locked, wrote_data=wrote)


def _select_agent_state(cconn, conn, args, prefer_resume=False):
    host = getattr(args, 'host', None)
    host_id = getattr(args, 'host_session_id', None)
    agent_id = getattr(args, 'agent_id', None) or 'root'
    if host_id:
        key = f'{(host or "portable").strip().lower()}:{host_id}'
        return cconn.execute(
            'SELECT * FROM agent_state WHERE host_session_key = ? AND agent_id = ?',
            (key, agent_id)
        ).fetchone()
    order = 'resume_required DESC, updated_ts DESC' if prefer_resume else 'updated_ts DESC'
    return cconn.execute(
        f'SELECT * FROM agent_state WHERE agent_id = ? ORDER BY {order} LIMIT 1',
        (agent_id,)
    ).fetchone()


def _continuity_status_payload(cconn, conn, args, cfg):
    state = _select_agent_state(cconn, conn, args, prefer_resume=True)
    pending_dir = os.path.join(_continuity_runtime_dir(args.db_path), 'pending')
    pending = len([x for x in os.listdir(pending_dir) if x.endswith('.json')]) \
        if os.path.isdir(pending_dir) else 0
    adapter_state = _effective_adapter_state(cconn, args)
    result = {
        'enabled': cfg['enabled'],
        'skill_version': SKILL_VERSION,
        'durable_schema_version': _get_meta(conn, 'schema_version'),
        'continuity_schema_version': _cmeta_get(cconn, 'schema_version'),
        **adapter_state,
        'pending_emergency_files': pending,
        'recovery_count': int(_cmeta_get(cconn, 'recovery_count') or 0),
        'hook_failure_count': int(_cmeta_get(cconn, 'hook_failure_count') or 0),
        'duplicate_hook_suppressions': int(
            _cmeta_get(cconn, 'duplicate_hook_suppressions') or 0
        ),
        'active_host_sessions': cconn.execute(
            "SELECT COUNT(*) AS c FROM host_sessions WHERE status = 'active'"
        ).fetchone()['c'],
        'compaction_count': cconn.execute(
            "SELECT COUNT(*) AS c FROM compaction_events WHERE phase = 'post'"
        ).fetchone()['c'],
        'checkpoint_due_count': cconn.execute(
            'SELECT COUNT(*) AS c FROM agent_state WHERE checkpoint_due = 1'
        ).fetchone()['c'],
        'active_root_agents': cconn.execute(
            "SELECT COUNT(*) AS c FROM agent_state WHERE agent_id = 'root'"
        ).fetchone()['c'],
        'active_subagents': cconn.execute(
            "SELECT COUNT(*) AS c FROM agent_state WHERE agent_id != 'root'"
        ).fetchone()['c'],
    }
    capsule_count = int(_cmeta_get(cconn, 'resume_capsule_count') or 0)
    capsule_total = int(_cmeta_get(cconn, 'resume_capsule_total_chars') or 0)
    result['average_resume_capsule_chars'] = (
        round(capsule_total / capsule_count, 1) if capsule_count else 0
    )
    result['promotion_retry_count'] = int(
        _cmeta_get(cconn, 'promotion_retry_count') or 0
    )
    stale = 0
    for checkpoint in cconn.execute(
        "SELECT updated_ts FROM checkpoints WHERE status = 'active'"
    ).fetchall():
        age = _age_hours(checkpoint['updated_ts'])
        if age is not None and age * 60 > cfg['checkpoint_max_age_minutes']:
            stale += 1
    result['stale_checkpoint_count'] = stale
    if not state:
        result.update({'checkpoint_id': None, 'resume_required': False,
                       'resume_capsule_needed': False,
                       'checkpoint_due': False, 'workspace_drift': False,
                       'agents': [], 'latest_promotion_count': 0,
                       'latest_promotion_status': None})
        return result
    cp = None
    reconciliation = {'required': False}
    age_minutes = None
    if state['last_checkpoint_id']:
        cp = cconn.execute(
            'SELECT * FROM checkpoints WHERE checkpoint_id = ?',
            (state['last_checkpoint_id'],)
        ).fetchone()
    if cp:
        age = _age_hours(cp['updated_ts'])
        age_minutes = None if age is None else round(age * 60, 1)
        try:
            reconciliation = reconcile_checkpoint(
                args.db_path, _checkpoint_payload_from_row(cp)
            )
        except ValueError as e:
            reconciliation = {'required': True, 'error': str(e)}
    current_ok = None
    current_path = os.path.join(os.path.dirname(args.db_path), 'CURRENT.md')
    if os.path.exists(current_path) and _cmeta_get(cconn, 'current_sha256'):
        with open(current_path, 'rb') as f:
            current_ok = hashlib.sha256(f.read()).hexdigest() == _cmeta_get(
                cconn, 'current_sha256'
            )
    result.update({
        'host_session_key': state['host_session_key'],
        'agent_id': state['agent_id'],
        'checkpoint_id': state['last_checkpoint_id'],
        'checkpoint_age_minutes': age_minutes,
        'last_durable_step_id': state['last_durable_step_id'],
        'tool_calls_since_checkpoint': state['tool_calls_since_checkpoint'],
        'checkpoint_due': bool(state['checkpoint_due']),
        'resume_required': bool(state['resume_required']),
        'resume_capsule_needed': bool(
            state['resume_required'] and (
                state['resume_read_generation'] is None or
                int(state['resume_read_generation']) != int(state['compaction_generation'])
            )
        ),
        'compaction_generation': state['compaction_generation'],
        'current_projection_checksum_ok': current_ok,
        'workspace_drift': bool(reconciliation.get('required')),
        'reconciliation': {k: v for k, v in reconciliation.items() if k != 'current'},
    })
    agent_rows = cconn.execute(
        """SELECT agent_id, agent_type, last_checkpoint_id,
                  tool_calls_since_checkpoint, checkpoint_due, resume_required,
                  compaction_generation, updated_ts
           FROM agent_state WHERE host_session_key = ?
           ORDER BY CASE WHEN agent_id = 'root' THEN 0 ELSE 1 END, agent_id""",
        (state['host_session_key'],)
    ).fetchall()
    result['agents'] = [
        {
            'agent_id': row['agent_id'], 'agent_type': row['agent_type'],
            'checkpoint_id': row['last_checkpoint_id'],
            'tool_calls_since_checkpoint': row['tool_calls_since_checkpoint'],
            'checkpoint_due': bool(row['checkpoint_due']),
            'resume_required': bool(row['resume_required']),
            'compaction_generation': row['compaction_generation'],
            'updated_ts': row['updated_ts'],
        }
        for row in agent_rows
    ]
    promo = None
    promo_status = None
    if state['last_checkpoint_id'] and _has_table(conn, 'checkpoint_promotions'):
        promo = conn.execute(
            'SELECT COUNT(*) AS c FROM checkpoint_promotions WHERE checkpoint_id = ?',
            (state['last_checkpoint_id'],)
        ).fetchone()['c']
        if cp:
            promo_status = cp['status']
    result['latest_promotion_count'] = promo or 0
    result['latest_promotion_status'] = promo_status
    return result


def cmd_continuity_status(conn, args):
    cfg = continuity_config(os.path.dirname(args.db_path), warn=True)
    if not cfg['enabled']:
        print(json.dumps({'enabled': False, 'skill_version': SKILL_VERSION,
                          **_effective_adapter_state(None, args)}, sort_keys=True))
        return
    cpath = continuity_db_path(args.db_path)
    if not os.path.exists(cpath):
        print(json.dumps({
            'enabled': True, 'initialised': False, 'skill_version': SKILL_VERSION,
            'durable_schema_version': _get_meta(conn, 'schema_version'),
            'continuity_schema_version': None,
            **_effective_adapter_state(None, args),
            'resume_required': False, 'checkpoint_due': False,
        }, sort_keys=True))
        return
    cconn, cpath, locked, cfg = _continuity_open(args, write=False, create=False)
    try:
        print(json.dumps(_continuity_status_payload(cconn, conn, args, cfg),
                         sort_keys=True))
    finally:
        _continuity_close(cconn, cpath, locked, wrote_data=False)


def cmd_refresh_projections(conn, args):
    """Regenerate continuity projections from SQLite without changing semantic state."""
    cconn, cpath, locked, cfg = _continuity_open(args, write=True, create=False)
    if not cfg['enabled'] or cconn is None:
        print('[refresh_projections] continuity plane is missing, disabled, or locked.',
              file=sys.stderr)
        sys.exit(2)
    wrote = False
    try:
        state = _select_agent_state(cconn, conn, args, prefer_resume=True)
        if not state:
            print('[refresh_projections] no agent state exists for this selection.',
                  file=sys.stderr)
            sys.exit(1)
        refresh_agent_projections(
            conn, cconn, args.db_path, state['host_session_key'], state['agent_id'], cfg
        )
        cconn.commit()
        wrote = True
        print(json.dumps({
            'ok': True,
            'host_session_key': state['host_session_key'],
            'agent_id': state['agent_id'],
            'checkpoint_id': state['last_checkpoint_id'],
            'generation': state['compaction_generation'],
            'resume_required': bool(state['resume_required']),
            'last_durable_step_id': state['last_durable_step_id'],
        }, sort_keys=True))
    except (OSError, ValueError, sqlite3.DatabaseError) as e:
        print(f'[refresh_projections] {e}', file=sys.stderr)
        sys.exit(7)
    finally:
        _continuity_close(cconn, cpath, locked, wrote_data=wrote)


def cmd_resume(conn, args):
    cconn, cpath, locked, cfg = _continuity_open(args, write=True, create=False)
    if not cfg['enabled']:
        print('Continuity is disabled; use durable boot/search only.')
        return
    if cconn is None:
        print('[resume] continuity plane is missing or locked.', file=sys.stderr)
        sys.exit(2)
    wrote = False
    try:
        imported, failed = import_pending_snapshots(cconn, conn, args)
        state = _select_agent_state(cconn, conn, args, prefer_resume=True)
        if not state:
            print('[resume] no continuity state exists for this project.', file=sys.stderr)
            sys.exit(1)
        cp = None
        if state['last_checkpoint_id']:
            cp = cconn.execute(
                'SELECT * FROM checkpoints WHERE checkpoint_id = ?',
                (state['last_checkpoint_id'],)
            ).fetchone()
        semantic_missing = cp is None
        if cp:
            try:
                payload = _checkpoint_payload_from_row(cp)
            except ValueError as e:
                print(f'[resume] {e}', file=sys.stderr)
                sys.exit(7)
        else:
            payload = _fallback_checkpoint_payload(state)
        reconciliation = reconcile_checkpoint(args.db_path, payload)
        capsule = _resume_capsule(
            payload, cp['checkpoint_id'] if cp else None,
            state['compaction_generation'],
            state['last_durable_step_id'] or _last_step_id(conn),
            bool(state['resume_required']), reconciliation,
            getattr(args, 'max_chars', None) or cfg['resume_capsule_max_chars'],
            semantic_missing=semantic_missing
        )
        cconn.execute(
            """UPDATE agent_state SET resume_read_generation = ?, updated_ts = ?
               WHERE host_session_key = ? AND agent_id = ?""",
            (state['compaction_generation'], utc_now(),
             state['host_session_key'], state['agent_id'])
        )
        _cmeta_set(cconn, 'recovery_count', int(_cmeta_get(cconn, 'recovery_count') or 0) + 1)
        _cmeta_set(cconn, 'resume_capsule_count',
                   int(_cmeta_get(cconn, 'resume_capsule_count') or 0) + 1)
        _cmeta_set(cconn, 'resume_capsule_total_chars',
                   int(_cmeta_get(cconn, 'resume_capsule_total_chars') or 0) +
                   len(capsule))
        cconn.commit()
        _refresh_agent_projections_warn(
            conn, cconn, args.db_path, state['host_session_key'], state['agent_id'], cfg
        )
        cconn.commit()
        wrote = True
        if getattr(args, 'format', 'markdown') == 'json':
            print(json.dumps({
                'ok': True, 'capsule': capsule,
                'checkpoint_id': cp['checkpoint_id'] if cp else None,
                'generation': state['compaction_generation'],
                'resume_required': bool(state['resume_required']),
                'semantic_checkpoint_missing': semantic_missing,
                'reconciliation': {k: v for k, v in reconciliation.items()
                                   if k != 'current'},
                'pending_imported': imported, 'pending_failed': failed,
            }, sort_keys=True))
        else:
            print(capsule, end='')
            if imported:
                print(f'\n[pending] imported {len(imported)} emergency snapshot(s).')
            for name, error in failed:
                print(f'[pending] WARNING: kept {name}: {error}', file=sys.stderr)
    finally:
        _continuity_close(cconn, cpath, locked, wrote_data=wrote)


def _event_idempotency(phase, trigger, event):
    basis = {
        'phase': phase, 'trigger': trigger,
        'session_id': event.get('session_id') or event.get('host_session_id'),
        'turn_id': event.get('turn_id') or event.get('host_turn_id'),
        'agent_id': event.get('agent_id') or 'root',
        'source': event.get('source'),
        'transcript_offset': event.get('transcript_offset') or event.get('record_id'),
    }
    return 'event:' + payload_hash(redact_value(basis))


def cmd_compaction_event(conn, args):
    try:
        event = _read_json_file(args.from_json, 'host event')
    except ValueError as e:
        print(f'[compaction_event] {e}', file=sys.stderr)
        sys.exit(6)
    phase, trigger = args.phase, args.trigger
    cconn, cpath, locked, cfg = _continuity_open(args, write=True, create=True)
    if not cfg['enabled']:
        print(json.dumps({'ok': True, 'enabled': False, 'phase': phase}))
        return
    if cconn is None:
        pending = write_pending_emergency(args.db_path, {
            'payload_version': 1, 'phase': 'pre_compact' if phase == 'pre' else phase,
            'trigger': trigger, 'event': event,
            'idempotency_key': getattr(args, 'idempotency_key', None),
        }, reason='continuity_lock_failed')
        print(json.dumps({'ok': False, 'fail_open': True, 'pending_file': pending,
                          'message': 'Continuity DB unavailable; redacted pending snapshot saved.'}))
        return
    wrote = False
    try:
        imported, failed = import_pending_snapshots(cconn, conn, args)
        wrote = bool(imported)
        key, agent_id, _ = _ensure_host_and_agent(cconn, conn, args, event)
        state = cconn.execute(
            'SELECT * FROM agent_state WHERE host_session_key = ? AND agent_id = ?',
            (key, agent_id)
        ).fetchone()
        cp = None
        if state['last_checkpoint_id']:
            cp = cconn.execute(
                'SELECT * FROM checkpoints WHERE checkpoint_id = ?',
                (state['last_checkpoint_id'],)
            ).fetchone()
        idem = getattr(args, 'idempotency_key', None) or _event_idempotency(
            phase, trigger, event
        )
        existing = cconn.execute(
            'SELECT * FROM compaction_events WHERE idempotency_key = ?', (idem,)
        ).fetchone()
        if existing:
            _cmeta_set(
                cconn, 'duplicate_hook_suppressions',
                int(_cmeta_get(cconn, 'duplicate_hook_suppressions') or 0) + 1
            )
            cconn.commit()
            _refresh_agent_projections_warn(
                conn, cconn, args.db_path, key, agent_id, cfg
            )
            cconn.commit()
            wrote = True
            print(json.dumps({
                'ok': True, 'deduplicated': True,
                'compaction_event_id': existing['compaction_event_id'],
                'generation': existing['generation'], 'phase': existing['phase'],
            }, sort_keys=True))
            return

        generation = int(state['compaction_generation'])
        snapshot_id = None
        if phase == 'pre':
            cp_payload = _checkpoint_payload_from_row(cp) if cp else {}
            snapshot = {
                'payload_version': 1,
                'latest_checkpoint_id': cp['checkpoint_id'] if cp else None,
                'last_durable_step_id': state['last_durable_step_id'] or _last_step_id(conn),
                'host': event.get('host') or getattr(args, 'host', None),
                'model': event.get('model'), 'session_id': event.get('session_id'),
                'turn_id': event.get('turn_id'), 'agent_id': agent_id,
                'agent_type': event.get('agent_type'), 'trigger': trigger,
                'compaction_generation': generation,
                'workspace': workspace_snapshot(args.db_path,
                                                cp_payload.get('working_files')),
                'recent_commands': _bounded_items(event.get('recent_commands'), 10, 300),
                'active_subagents': _bounded_items(event.get('active_subagents'), 20, 200),
                'transcript_path': event.get('transcript_path'),
                'transcript_offset': event.get('transcript_offset') or event.get('record_id'),
                'context_usage': event.get('context_usage'),
            }
            snapshot_id, _ = _insert_emergency_snapshot(
                cconn, key, agent_id, cp['checkpoint_id'] if cp else None,
                'pre_compact', trigger, snapshot, idem + ':snapshot'
            )
            cconn.execute(
                """UPDATE agent_state SET resume_required = 1, updated_ts = ?
                   WHERE host_session_key = ? AND agent_id = ?""",
                (utc_now(), key, agent_id)
            )
        elif phase == 'post':
            generation += 1
            cconn.execute(
                """UPDATE agent_state SET compaction_generation = ?,
                   resume_required = 1, resume_read_generation = NULL, updated_ts = ?
                   WHERE host_session_key = ? AND agent_id = ?""",
                (generation, utc_now(), key, agent_id)
            )
            cconn.execute(
                """UPDATE host_sessions SET compaction_generation =
                   CASE WHEN compaction_generation < ? THEN ? ELSE compaction_generation END,
                   updated_ts = ? WHERE host_session_key = ?""",
                (generation, generation, utc_now(), key)
            )
        elif phase == 'recovered':
            if event.get('successful_post_recovery_save'):
                cconn.execute(
                    """UPDATE agent_state SET resume_required = 0,
                       recovered_generation = compaction_generation, updated_ts = ?
                       WHERE host_session_key = ? AND agent_id = ?""",
                    (utc_now(), key, agent_id)
                )

        summary_hash = summary_redacted = None
        summary_path = getattr(args, 'compact_summary_file', None)
        if phase == 'post' and summary_path:
            try:
                with open(summary_path, encoding='utf-8') as f:
                    raw_summary = f.read(200000)
                summary_hash = hashlib.sha256(raw_summary.encode()).hexdigest()
                if cfg['store_vendor_compact_summary'] == 'redacted':
                    summary_redacted = _clip(redact_text(raw_summary), 4800)
                elif cfg['store_vendor_compact_summary'] == 'none':
                    summary_hash = None
            except OSError as e:
                print(f'[compaction_event] WARNING: compact summary unreadable: {e}',
                      file=sys.stderr)
        comp_id = _next_continuity_id(
            cconn, 'compaction_events', 'compaction_event_id', 'COMP-'
        )
        cconn.execute(
            """INSERT INTO compaction_events
               (compaction_event_id, host_session_key, agent_id, generation, phase,
                trigger, checkpoint_id, snapshot_id, vendor_summary_sha256,
                vendor_summary_redacted, created_ts, idempotency_key)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (comp_id, key, agent_id, generation, phase, trigger,
             cp['checkpoint_id'] if cp else None, snapshot_id,
             summary_hash, summary_redacted, utc_now(), idem)
        )
        cconn.commit()
        _refresh_agent_projections_warn(
            conn, cconn, args.db_path, key, agent_id, cfg
        )
        cconn.commit()
        wrote = True
        print(json.dumps({
            'ok': True, 'fail_open': True, 'deduplicated': False,
            'compaction_event_id': comp_id, 'snapshot_id': snapshot_id,
            'checkpoint_id': cp['checkpoint_id'] if cp else None,
            'semantic_checkpoint_missing': cp is None, 'generation': generation,
            'phase': phase, 'resume_required': phase != 'recovered' or
            not bool(event.get('successful_post_recovery_save')),
            'manual_block_recommended': bool(
                phase == 'pre' and trigger == 'manual' and cp is None and
                cfg['block_manual_compact_without_checkpoint']
            ),
            'pending_imported': len(imported), 'pending_failed': failed,
        }, sort_keys=True))
    finally:
        _continuity_close(cconn, cpath, locked, wrote_data=wrote)


def _ensure_open_session_for_promotion(conn):
    row = conn.execute(
        'SELECT session_id FROM sessions WHERE end_ts IS NULL '
        'ORDER BY start_ts DESC LIMIT 1'
    ).fetchone()
    if row:
        return row['session_id']
    now = datetime.now(timezone.utc)
    base = now.strftime('S-%Y%m%d-%H%M')
    session_id = base
    if conn.execute('SELECT 1 FROM sessions WHERE session_id = ?', (session_id,)).fetchone():
        session_id = now.strftime('S-%Y%m%d-%H%M%S')
    conn.execute(
        'INSERT INTO sessions (session_id, start_ts) VALUES (?, ?)',
        (session_id, utc_now())
    )
    return session_id


def _promotion_tags(item):
    tags = normalize_tags(item.get('tags'))
    count = len([x for x in (tags or '').split(',') if x.strip()])
    if count < 3 or count > 6:
        raise ValueError(
            f"promotion item {item.get('item_key')!r} must have 3 to 6 tags (got {count})"
        )
    return tags


def _append_changelog_entry(db_path, step_id, session_id, step_type, summary):
    path = os.path.join(os.path.dirname(db_path), 'CHANGELOG.md')
    try:
        with open(path, encoding='utf-8') as f:
            text = f.read()
    except OSError:
        text = '# Project Memory Changelog\n'
    line = f'- [{local_now()}] {step_id} | {session_id} | {step_type} | {summary}'
    if line not in text.splitlines():
        atomic_write_text(path, text.rstrip() + '\n' + line + '\n')


def _create_promoted_item(conn, args, item):
    kind = str(item.get('kind') or '').strip().lower()
    item_key = str(item.get('item_key') or '').strip()
    if not item_key:
        raise ValueError('every promotion item needs a stable non-empty item_key')
    if kind not in ('step', 'task', 'decision', 'artifact'):
        raise ValueError(f'promotion item {item_key!r} has unsupported kind {kind!r}')
    tags = _promotion_tags(item)
    index_visibility = item.get('index_visibility')
    index_group = item.get('index_group')
    if index_visibility not in (None, 'auto', 'pinned', 'hidden'):
        raise ValueError(
            f'promotion item {item_key!r} has invalid index_visibility '
            f'{index_visibility!r}'
        )
    now = utc_now()
    last_step = _last_step_id(conn)

    if kind == 'step':
        summary = str(item.get('summary') or '').strip()
        step_type = str(item.get('type') or '').strip()
        allowed = {'implementation', 'decision', 'task_update', 'reflection',
                   'human_edit', 'maintenance', 'session_summary', 'setup'}
        if not summary or step_type not in allowed:
            raise ValueError(
                f'promotion step {item_key!r} needs summary and a valid durable type'
            )
        session_id = _ensure_open_session_for_promotion(conn)
        ref_id = _next_id(conn, 'steps', 'step_id', 'STEP-')
        details = item.get('details')
        files = item.get('files')
        conn.execute(
            """INSERT INTO steps
               (step_id, ts, session_id, type, summary, details, files_changed,
                related_task_id, related_decision_id, tags)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (ref_id, now, session_id, step_type, summary, details, files,
             item.get('task'), item.get('decision'), tags)
        )
        if item.get('task'):
            conn.execute(
                'UPDATE tasks SET last_step_id = ?, updated_ts = ? WHERE task_id = ?',
                (ref_id, now, item['task'])
            )
        if item.get('decision'):
            conn.execute(
                'UPDATE decisions SET last_step_id = ?, updated_ts = ? WHERE decision_id = ?',
                (ref_id, now, item['decision'])
            )
        if files:
            _track_files(conn, str(files), args.db_path)
        _fts_upsert(conn, 'steps', ref_id, summary, details, tags, files)
        maybe_embed(conn, args.db_path, os.path.dirname(args.db_path),
                    'steps', ref_id, summary, details, tags)
        return kind, ref_id, {'session_id': session_id, 'type': step_type,
                              'summary': summary}

    if kind == 'task':
        summary = str(item.get('summary') or '').strip()
        status = str(item.get('status') or '').strip()
        if not summary or not status:
            raise ValueError(f'promotion task {item_key!r} needs status and summary')
        ref_id = _next_id(conn, 'tasks', 'task_id', 'TASK-')
        conn.execute(
            """INSERT INTO tasks
               (task_id, status, summary, last_step_id, updated_ts, tags)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (ref_id, status, summary, last_step, now, tags)
        )
        _fts_upsert(conn, 'tasks', ref_id, summary, '', tags, status)
        if index_visibility is not None or index_group is not None:
            _apply_index_policy(conn, 'task', ref_id, index_visibility, index_group)
        maybe_embed(conn, args.db_path, os.path.dirname(args.db_path),
                    'tasks', ref_id, summary, '', tags)
        return kind, ref_id, {}

    if kind == 'decision':
        summary = str(item.get('summary') or '').strip()
        status = str(item.get('status') or '').strip()
        rationale = item.get('rationale')
        if not summary or not status:
            raise ValueError(f'promotion decision {item_key!r} needs status and summary')
        ref_id = _next_id(conn, 'decisions', 'decision_id', 'DEC-')
        conn.execute(
            """INSERT INTO decisions
               (decision_id, status, summary, rationale, last_step_id, updated_ts, tags)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (ref_id, status, summary, rationale, last_step, now, tags)
        )
        _fts_upsert(conn, 'decisions', ref_id, summary, rationale, tags, status)
        if index_visibility is not None or index_group is not None:
            _apply_index_policy(conn, 'decision', ref_id, index_visibility, index_group)
        maybe_embed(conn, args.db_path, os.path.dirname(args.db_path),
                    'decisions', ref_id, summary, rationale, tags)
        return kind, ref_id, {}

    path = str(item.get('path') or '').strip()
    if not path:
        raise ValueError(f'promotion artifact {item_key!r} needs path')
    ref_id = _next_id(conn, 'artifacts', 'artifact_id', 'ART-')
    description = item.get('description')
    conn.execute(
        """INSERT INTO artifacts
           (artifact_id, path, description, last_step_id, updated_ts, tags)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (ref_id, path, description, last_step, now, tags)
    )
    _fts_upsert(conn, 'artifacts', ref_id, description, '', tags, path)
    if index_visibility is not None or index_group is not None:
        _apply_index_policy(conn, 'artifact', ref_id, index_visibility, index_group)
    maybe_embed(conn, args.db_path, os.path.dirname(args.db_path),
                'artifacts', ref_id, description, '', tags)
    return kind, ref_id, {}


def cmd_promote_checkpoint(conn, args):
    """Idempotently promote explicitly classified checkpoint items."""
    if not _has_table(conn, 'checkpoint_promotions'):
        print('[promote_checkpoint] durable schema v6 is required; run upgrade first.',
              file=sys.stderr)
        sys.exit(5)
    try:
        plan = redact_value(_read_json_file(args.from_json, 'promotion plan'))
    except ValueError as e:
        print(f'[promote_checkpoint] {e}', file=sys.stderr)
        sys.exit(6)
    checkpoint_id = str(plan.get('checkpoint_id') or '').strip()
    items = plan.get('items')
    if not checkpoint_id or not isinstance(items, list) or not items:
        print('[promote_checkpoint] checkpoint_id and a non-empty items list are required.',
              file=sys.stderr)
        sys.exit(6)
    item_keys = [str(x.get('item_key') or '') for x in items if isinstance(x, dict)]
    if len(item_keys) != len(items) or len(set(item_keys)) != len(item_keys):
        print('[promote_checkpoint] every item_key must be present and unique.', file=sys.stderr)
        sys.exit(6)

    cconn, cpath, locked, cfg = _continuity_open(args, write=True, create=False)
    if cconn is None:
        print('[promote_checkpoint] continuity plane is missing or locked.', file=sys.stderr)
        sys.exit(2)
    wrote_c = False
    try:
        cp = cconn.execute(
            'SELECT * FROM checkpoints WHERE checkpoint_id = ?', (checkpoint_id,)
        ).fetchone()
        if not cp:
            print(f'[promote_checkpoint] checkpoint {checkpoint_id} not found.',
                  file=sys.stderr)
            sys.exit(1)
        try:
            _checkpoint_payload_from_row(cp)
        except ValueError as e:
            print(f'[promote_checkpoint] {e}', file=sys.stderr)
            sys.exit(7)

        results = []
        new_steps = []
        conn.execute('SAVEPOINT checkpoint_promotion')
        try:
            for item in items:
                item_key = str(item['item_key'])
                existing = conn.execute(
                    """SELECT kind, ref_id FROM checkpoint_promotions
                       WHERE checkpoint_id = ? AND item_key = ?""",
                    (checkpoint_id, item_key)
                ).fetchone()
                if existing:
                    results.append({'item_key': item_key, 'kind': existing['kind'],
                                    'ref_id': existing['ref_id'], 'reused': True})
                    continue
                kind, ref_id, extra = _create_promoted_item(conn, args, item)
                conn.execute(
                    """INSERT INTO checkpoint_promotions
                       (checkpoint_id, item_key, kind, ref_id, promoted_ts)
                       VALUES (?, ?, ?, ?, ?)""",
                    (checkpoint_id, item_key, kind, ref_id, utc_now())
                )
                results.append({'item_key': item_key, 'kind': kind,
                                'ref_id': ref_id, 'reused': False})
                if kind == 'step':
                    new_steps.append((ref_id, extra))
            conn.execute('RELEASE SAVEPOINT checkpoint_promotion')
            conn.commit()
        except Exception:
            conn.execute('ROLLBACK TO SAVEPOINT checkpoint_promotion')
            conn.execute('RELEASE SAVEPOINT checkpoint_promotion')
            raise

        # Durable commit and copy-writeback happen before the provisional status update.
        # A crash after this point is repaired on retry from checkpoint_promotions.
        _checkpoint(conn)
        for step_id, extra in new_steps:
            _append_changelog_entry(
                args.db_path, step_id, extra['session_id'], extra['type'], extra['summary']
            )

        linked = conn.execute(
            'SELECT COUNT(*) AS c FROM checkpoint_promotions WHERE checkpoint_id = ?',
            (checkpoint_id,)
        ).fetchone()['c']
        status = 'promoted' if linked >= len(items) else 'partially_promoted'
        cconn.execute(
            'UPDATE checkpoints SET status = ?, updated_ts = ? WHERE checkpoint_id = ?',
            (status, utc_now(), checkpoint_id)
        )
        retries = sum(1 for item in results if item.get('reused'))
        if retries:
            _cmeta_set(cconn, 'promotion_retry_count',
                       int(_cmeta_get(cconn, 'promotion_retry_count') or 0) + retries)
        cconn.execute(
            """UPDATE agent_state SET last_durable_step_id = ?,
               tool_calls_since_checkpoint = 0, checkpoint_due = 0, updated_ts = ?
               WHERE host_session_key = ? AND agent_id = ?""",
            (_last_step_id(conn), utc_now(), cp['host_session_key'], cp['agent_id'])
        )
        cconn.commit()
        _refresh_agent_projections_warn(
            conn, cconn, args.db_path, cp['host_session_key'], cp['agent_id'], cfg
        )
        cconn.commit()
        wrote_c = True
        print(json.dumps({
            'ok': True, 'checkpoint_id': checkpoint_id, 'status': status,
            'durable_ids': results, 'last_durable_step_id': _last_step_id(conn),
        }, sort_keys=True))
    except ValueError as e:
        print(f'[promote_checkpoint] {e}', file=sys.stderr)
        sys.exit(6)
    finally:
        _continuity_close(cconn, cpath, locked, wrote_data=wrote_c)


def cmd_status(conn, args):
    """Print a quick status summary."""
    db_dir = os.path.dirname(args.db_path)
    version = _get_meta(conn, 'schema_version') or '(not set)'
    sessions = conn.execute("SELECT COUNT(*) as c FROM sessions").fetchone()['c']
    steps = conn.execute("SELECT COUNT(*) as c FROM steps").fetchone()['c']
    tasks_active = conn.execute(
        "SELECT COUNT(*) as c FROM tasks WHERE status IN ('in_progress', 'pending')"
    ).fetchone()['c']
    tasks_done = conn.execute(
        "SELECT COUNT(*) as c FROM tasks WHERE status = 'completed'"
    ).fetchone()['c']
    decisions = conn.execute("SELECT COUNT(*) as c FROM decisions").fetchone()['c']
    artifacts = conn.execute("SELECT COUNT(*) as c FROM artifacts").fetchone()['c']

    print(f"Schema version: {version}")
    print(f"Sessions: {sessions}")
    print(f"Steps: {steps}")
    print(f"Tasks: {tasks_active} active, {tasks_done} completed")
    print(f"Decisions: {decisions}")
    print(f"Artifacts: {artifacts}")
    if _index_schema_current(conn):
        freshness = projection_freshness(conn, args.db_path)
        state = freshness['state']
        if state:
            print(f"INDEX projection: source={state['source_revision']} "
                  f"projected={state['projected_revision']} "
                  f"trusted={str(freshness['trusted']).lower()} "
                  f"lines={state['line_count'] or 0} chars={state['char_count'] or 0} "
                  f"tokens~={state['token_estimate'] or 0} "
                  f"overflow={state['overflow_mode']}")
    else:
        print('INDEX projection: unavailable (schema 6 required)')

    if _has_table(conn, 'mem_fts'):
        try:
            print(f"FTS rows: {conn.execute('SELECT COUNT(*) AS c FROM mem_fts').fetchone()['c']}")
        except sqlite3.DatabaseError:
            pass
    if _has_table(conn, 'embeddings'):
        rows = conn.execute(
            "SELECT model, COUNT(*) AS c FROM embeddings GROUP BY model"
        ).fetchall()
        for r in rows:
            print(f"Vectors ({r['model']}): {r['c']}")

    last_step = _last_step_id(conn)
    if last_step:
        ts_row = conn.execute("SELECT ts FROM steps WHERE step_id = ?", (last_step,)).fetchone()
        print(f"Last step: {last_step} ({_fmt_age(_age_hours(ts_row['ts']))})")
    if os.path.exists(args.db_path):
        print(f"DB size: {os.path.getsize(args.db_path)} bytes")
    print(f"Backup: {'present' if os.path.exists(args.db_path + '.bak') else 'none yet'}")
    print(capability_line(conn, args.db_path, db_dir, allow_probe=False))
    cfg = continuity_config(db_dir)
    cpath = continuity_db_path(args.db_path)
    adapter_state = _effective_adapter_state(None, args)
    if not cfg['enabled']:
        print('Continuity: disabled')
    elif not os.path.exists(cpath):
        print('Continuity: not initialised')
    else:
        cconn, cpath, locked, cfg = _continuity_open(args, write=False, create=False)
        try:
            state = _continuity_status_payload(cconn, conn, args, cfg)
            adapter_state = state
            print(f"Continuity: schema v{state.get('continuity_schema_version')} · "
                  f"checkpoint {state.get('checkpoint_id') or 'none'} · "
                  f"generation {state.get('compaction_generation', 0)} · "
                  f"resume_required={str(bool(state.get('resume_required'))).lower()} · "
                  f"tool_gap={state.get('tool_calls_since_checkpoint', 0)}")
        finally:
            _continuity_close(cconn, cpath, locked, wrote_data=False)
    print(f"Host adapter: {adapter_state.get('adapter_mode')} · source "
          f"{adapter_state.get('hook_capabilities_source')} · hooks "
          f"{','.join(adapter_state.get('hook_capabilities') or []) or 'none detected'} · "
          f"last_seen={adapter_state.get('hook_last_seen_ts') or 'none'} · "
          f"fresh={str(bool(adapter_state.get('hook_heartbeat_fresh'))).lower()}")


def cmd_healthcheck(conn, args):
    """Run a full healthcheck on the memory system (budgets read from config.yaml)."""
    issues = []
    ok = []
    notices = []
    db_dir = os.path.dirname(args.db_path)

    # 0. SQLite integrity
    try:
        qc = conn.execute("PRAGMA quick_check").fetchone()[0]
        if qc == 'ok':
            ok.append("SQLite integrity OK (quick_check)")
        else:
            issues.append(f"SQLite integrity problem: {qc} -- restore from memory.sqlite.bak")
    except sqlite3.DatabaseError as e:
        issues.append(f"SQLite integrity check failed: {e} -- restore from memory.sqlite.bak")

    # 1. Schema version
    version = _get_meta(conn, 'schema_version')
    if version == SCHEMA_VERSION:
        ok.append(f"Schema v{version} (current)")
    elif version and db_is_newer_than_script(conn):
        issues.append(f"Schema v{version} is NEWER than this script (v{SCHEMA_VERSION}). "
                      f"Writes are blocked. Update memory_db.py from the installed skill.")
    elif version:
        issues.append(f"Schema v{version} is outdated (current: v{SCHEMA_VERSION}). Run 'migrate'.")
    else:
        issues.append("No schema version set. Run 'migrate' to upgrade.")

    # 2. Tables
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()]
    expected = {'sessions', 'steps', 'tasks', 'decisions', 'artifacts', 'files',
                'meta', 'embeddings', 'checkpoint_promotions', 'index_snapshot',
                'index_item_policy', 'index_projection_state'}
    missing = expected - set(tables)
    if missing:
        issues.append(f"Missing tables: {', '.join(sorted(missing))}")
    else:
        ok.append(f"All {len(expected)} tables present")

    # 2b. Retrieval tier
    if fts_available(conn):
        n_fts = conn.execute("SELECT COUNT(*) AS c FROM mem_fts").fetchone()['c']
        n_base = sum(len(_fts_rows_for(conn, k)) for k in FTS_KINDS)
        if n_fts == n_base:
            ok.append(f"FTS5 index in sync ({n_fts} rows)")
        else:
            issues.append(f"FTS5 index out of sync ({n_fts} indexed vs {n_base} rows) "
                          f"-- run reindex_fts")
    else:
        ok.append("FTS5 unavailable -- running at tier 0 (LIKE). Search still works.")
    ok.append(capability_line(conn, args.db_path, db_dir, allow_probe=False))

    # 3. Data counts
    sessions = conn.execute("SELECT COUNT(*) as c FROM sessions").fetchone()['c']
    steps = conn.execute("SELECT COUNT(*) as c FROM steps").fetchone()['c']
    ok.append(f"{sessions} sessions, {steps} steps recorded")

    # 4. Orphaned sessions
    orphaned = conn.execute("""
        SELECT session_id, start_ts FROM sessions
        WHERE end_ts IS NULL ORDER BY start_ts DESC
    """).fetchall()
    if len(orphaned) > 1:
        orphan_ids = [r['session_id'] for r in orphaned[1:]]
        issues.append(f"Orphaned open sessions (not latest): {', '.join(orphan_ids)} "
                      f"-- run 'close_orphans' to close them at their last step")
    elif len(orphaned) == 1:
        ok.append(f"Current open session: {orphaned[0]['session_id']}")
    else:
        ok.append("No open sessions")

    # 5. Durable INDEX projection state, trust, size bands, and curation findings.
    policy = index_config(db_dir)
    if policy['legacy_explicit_60']:
        notices.append(
            'Legacy explicit index_max_lines=60 preserved; effective '
            'target/review/max=60/60/60. Run upgrade --adopt-index-defaults to opt '
            'in to 100/120/150.'
        )
    elif policy['partial_policy']:
        notices.append(
            f"Partial explicit INDEX policy is active; effective target/review/max="
            f"{policy['target_lines']}/{policy['review_lines']}/{policy['max_lines']}."
        )
    issues.extend(policy['warnings'])

    if not _index_schema_current(conn):
        issues.append('CRITICAL: schema-6 INDEX tables or one of the 21 dirty triggers '
                      'is missing')
    else:
        freshness = projection_freshness(conn, args.db_path)
        state = freshness['state']
        if freshness['trusted']:
            ok.append('INDEX projection is trusted')
        else:
            for reason in freshness['reasons']:
                if ('deterministic renderer invariant' in reason or
                        (state and state['projected_revision'] > state['source_revision'])):
                    issues.append(f'CRITICAL: {reason}')
                else:
                    issues.append(reason)

        rendered = render_index_projection(
            conn, args.db_path,
            generated_ts=(state['generated_ts'] if state and state['generated_ts'] else utc_now()),
        )

        if state:
            lines = int(state['line_count'] or 0)
            chars = int(state['char_count'] or 0)
            size_summary = (
                f"INDEX revision {state['source_revision']}/{state['projected_revision']}; "
                f"trusted={str(freshness['trusted']).lower()}; {lines} lines, {chars} "
                f"chars, {int(state['byte_count'] or 0)} bytes, "
                f"~{int(state['token_estimate'] or 0)} tokens; thresholds "
                f"{policy['target_lines']}/{policy['review_lines']}/{policy['max_lines']} "
                f"lines and {policy['target_chars']}/{policy['review_chars']}/"
                f"{policy['max_chars']} chars; mandatory "
                f"{int(state['mandatory_entries'] or 0)}, optional "
                f"{int(state['optional_entries'] or 0)}, omitted "
                f"{int(state['omitted_optional_entries'] or 0)}, groups "
                f"{int(state['group_count'] or 0)}, longest line "
                f"{int(state['longest_line_chars'] or 0)}, overflow "
                f"{state['overflow_mode']}; snapshot "
                f"{rendered['snapshot_source']}/"
                f"{rendered['snapshot_as_of_step_id'] or 'none'}."
            )
            over_max = lines > policy['max_lines'] or chars > policy['max_chars']
            at_review = lines >= policy['review_lines'] or chars >= policy['review_chars']
            above_target = lines > policy['target_lines'] or chars > policy['target_chars']
            if over_max:
                if state['overflow_mode'] == 'mandatory_above_max':
                    issues.append(
                        'CRITICAL: Mandatory INDEX content requires '
                        f'{lines} lines and {chars} characters, above the hard ceilings '
                        f"of {policy['max_lines']} lines and {policy['max_chars']} "
                        'characters. All mandatory entries were retained; no durable '
                        'rows were deleted. Curate groups/statuses or explicitly revise '
                        'configuration.'
                    )
                else:
                    issues.append('CRITICAL: ' + size_summary)
            elif at_review:
                issues.append(size_summary)
            elif above_target:
                notices.append(size_summary)
            else:
                ok.append(size_summary)

            urgent_lines = max(policy['review_lines'], math.ceil(0.90 * policy['max_lines']))
            urgent_chars = max(policy['review_chars'], math.ceil(0.90 * policy['max_chars']))
            if not over_max and (lines >= urgent_lines or chars >= urgent_chars):
                issues.append('INDEX curation is urgent near the hard ceiling')
            if int(state['longest_line_chars'] or 0) > INDEX_ENTRY_MAX_CHARS:
                issues.append(f"INDEX longest line is {state['longest_line_chars']} "
                              f"characters (entity cap {INDEX_ENTRY_MAX_CHARS})")
            if int(state['group_count'] or 0) > 12:
                notices.append(f"INDEX displays {state['group_count']} groups; review "
                               'whether explicit grouping can be simplified')

        if rendered['snapshot_source'] == 'generated':
            notices.append('Generated fallback State Snapshot is in use')
        snapshot_row = conn.execute(
            'SELECT bullets_json, source, as_of_step_id FROM index_snapshot '
            'WHERE singleton = 1'
        ).fetchone()
        if snapshot_row:
            try:
                stored_bullets = json.loads(snapshot_row['bullets_json'])
            except (TypeError, ValueError):
                stored_bullets = []
                issues.append('Stored State Snapshot JSON is invalid')
            if any(
                isinstance(value, str) and _snapshot_is_placeholder(value)
                for value in stored_bullets
            ) or any(_snapshot_is_placeholder(value)
                     for value in rendered['snapshot_bullets']):
                issues.append('Stored or rendered State Snapshot contains a placeholder')
            if len(stored_bullets) > policy['state_bullets']:
                notices.append(
                    f"State Snapshot stores {len(stored_bullets)} bullets; "
                    f"{policy['state_bullets']} are currently displayed"
                )
            as_of = snapshot_row['as_of_step_id']
            current_step = _last_step_id(conn)
            as_of_num = _numeric_id(as_of) if as_of else -1
            current_num = _numeric_id(current_step) if current_step else -1
            if not as_of or as_of_num < 0 or current_num < 0:
                notices.append(
                    'State Snapshot lag cannot be calculated because as_of_step_id '
                    'or current last_step is null or nonstandard'
                )
            elif current_num > as_of_num:
                lag = current_num - as_of_num
                message = (
                    f"State Snapshot as_of_step_id {as_of} is {lag} step(s) behind "
                    f"{current_step}"
                )
                if lag > 25:
                    issues.append(message)
                else:
                    notices.append(message)

        for group, count in sorted(rendered['visible_group_counts'].items()):
            if count > 25:
                notices.append(
                    f"INDEX group {group!r} has {count} visible entries"
                )
        if (rendered['visible_group_counts'].get('General', 0) > 20 and
                any(group != 'General' for group in rendered['visible_group_counts'])):
            notices.append(
                'INDEX General group has more than 20 entries while named groups '
                'exist; consider explicit classification'
            )

        index_path = os.path.join(db_dir, 'INDEX.md')
        try:
            with open(index_path, encoding='utf-8') as handle:
                index_text = handle.read()
        except OSError:
            index_text = ''
        rendered_ids = []
        for line in index_text.splitlines():
            if line.startswith('- ') and '(last_step:' in line:
                match = re.search(r'\b((?:TASK|DEC|ART)-[A-Za-z0-9._-]+)\b', line)
                if match:
                    rendered_ids.append(match.group(1))
        duplicate_ids = sorted(
            ref_id for ref_id in set(rendered_ids) if rendered_ids.count(ref_id) > 1
        )
        if duplicate_ids:
            issues.append('CRITICAL: duplicate entity IDs in INDEX: ' +
                          ', '.join(duplicate_ids[:10]))
        clean_hash_valid = bool(
            state and state['source_revision'] == state['projected_revision'] and
            hashlib.sha256(index_text.encode('utf-8')).hexdigest() == state['content_sha256']
        )
        if clean_hash_valid:
            missing_mandatory = sorted(set(rendered['mandatory_ids']) - set(rendered_ids))
            if missing_mandatory:
                issues.append('CRITICAL: supposedly clean INDEX is missing mandatory '
                              'entities: ' + ', '.join(missing_mandatory[:10]))
        if index_text:
            for pointer_issue in _index_pointer_issues(conn, index_path):
                if clean_hash_valid:
                    issues.append('CRITICAL: ' + pointer_issue)
                else:
                    issues.append(pointer_issue)
        for finding in rendered['findings']:
            if finding.startswith('unknown '):
                notices.append(finding)
            else:
                issues.append(finding)

    # 6. Required files
    for fname in ['config.yaml', 'BOOT.md']:
        fpath = os.path.join(db_dir, fname)
        if os.path.exists(fpath):
            ok.append(f"{fname} exists")
        else:
            issues.append(f"{fname} is missing")

    # 6b. Journal hygiene — critical, because this is how a database silently reverts
    jf = journal_findings(conn)
    if jf['stale'] or jf['cleared']:
        issues.append(
            "CRITICAL: a stale SQLite journal was found beside the database and "
            "neutralised (" + "; ".join(jf['stale'] + jf['cleared']) + "). Left alone "
            "it could have rolled the database back. Potential recovery data was "
            "quarantined in .stale-*.bak file(s). Verify the counts above look right.")
    if jf['derived']:
        ok.append("Rebuildable SQLite -shm state removed (no database content; no "
                  "recovery backup needed): " + "; ".join(jf['derived']))
    if jf['empty']:
        ok.append("Empty SQLite sidecar state removed: " + "; ".join(jf['empty']))
    if jf['failed']:
        issues.append("CRITICAL: journal file(s) could not be cleared: "
                      + "; ".join(jf['failed'])
                      + ". Retry when nothing else is running.")
    if jf['kept']:
        ok.append(f"Live SQLite journal present and applied normally ({jf['kept'][0]})")
    leftover = [s for s in JOURNAL_SUFFIXES if os.path.exists(args.db_path + s)]
    leftover_data = [s for s in leftover if s != '-shm']
    active_direct = bool(_conn_meta.get(id(conn), {}).get('direct'))
    if jf['skipped']:
        issues.append("CRITICAL: SQLite sidecars could not be evaluated because "
                      + "; ".join(jf['skipped']) + ". Retry when nothing else is "
                      "writing.")
    elif leftover and active_direct:
        # WAL mode creates its own sidecars while this healthcheck connection is open.
        # They are active state, not leftovers; finish_conn checkpoints/clears them.
        ok.append("Active direct-IO SQLite sidecars present (checkpointed or removed "
                  "when this connection closes): "
                  + ", ".join('memory.sqlite' + s for s in leftover))
    elif leftover_data and not jf['kept']:
        issues.append(
            "CRITICAL: journal file(s) still present beside the database: "
            + ", ".join('memory.sqlite' + s for s in leftover_data)
            + ". They could not be evaluated -- another process may hold the write "
              "lock. Retry when nothing else is running.")
    elif leftover == ['-shm']:
        ok.append("Active connection WAL index present (rebuildable -shm; removed on "
                  "close)")
    elif not leftover and not jf['stale'] and not jf['cleared'] and not jf['derived'] \
            and not jf['empty']:
        ok.append("No stray journal files beside the database")

    # 7. Backup + lock hygiene
    bak = args.db_path + '.bak'
    if os.path.exists(bak):
        ok.append("Backup memory.sqlite.bak present")
    else:
        ok.append("No backup yet (created automatically on next write)")
    lock = _lock_path(args.db_path)
    if os.path.exists(lock):
        try:
            age = time.time() - os.path.getmtime(lock)
            if age > LOCK_STALE_SECONDS:
                issues.append(f"Stale lock file ({int(age)}s old) -- delete {lock}")
            elif not lock_held_by_other(args.db_path):
                ok.append('Current process owns the durable write lock')
            else:
                issues.append("Lock file present -- another session may be writing right now")
        except OSError:
            pass

    # 8. CHANGELOG budget
    changelog_budget = read_config_int(db_dir, 'changelog_max_lines', 300)
    changelog_path = os.path.join(db_dir, 'CHANGELOG.md')
    if os.path.exists(changelog_path):
        with open(changelog_path) as f:
            cl_lines = len(f.read().splitlines())
        if cl_lines > changelog_budget:
            issues.append(f"CHANGELOG.md has {cl_lines} lines (budget {changelog_budget}) "
                          f"-- rotate oldest entries to ARCHIVE/CHANGELOG-YYYY-MM.md")
        else:
            ok.append(f"CHANGELOG.md within budget ({cl_lines}/{changelog_budget} lines)")

    # 9. File drift
    changed, missing_files = _file_drift(conn, args.db_path)
    if changed or missing_files:
        issues.append(f"File drift: {len(changed)} changed, {len(missing_files)} missing "
                      f"-- run check_files, then log a human_edit step")
    else:
        ok.append("No file drift among tracked files")

    # 10. Continuity plane (read-only: healthcheck never repairs or imports)
    ccfg = continuity_config(db_dir)
    cpath = continuity_db_path(args.db_path)
    if not ccfg['enabled']:
        notices.append('Continuity is disabled; v5.5 durable behavior remains active')
    elif not os.path.exists(cpath):
        issues.append('Continuity plane is not initialised -- run the consent-gated v6 upgrade')
    else:
        cconn = None
        try:
            cconn, cpath, clocked, _ = _continuity_open(args, write=False, create=False)
            cqc = cconn.execute('PRAGMA quick_check').fetchone()[0]
            if cqc == 'ok':
                ok.append('Continuity SQLite integrity OK (quick_check)')
            else:
                issues.append('CRITICAL: continuity SQLite integrity problem: ' + str(cqc))
            cv = _cmeta_get(cconn, 'schema_version')
            if cv == CONTINUITY_SCHEMA_VERSION:
                ok.append(f'Continuity schema v{cv} (current)')
            else:
                issues.append(f'Continuity schema v{cv or "unset"} is not current '
                              f'(expected v{CONTINUITY_SCHEMA_VERSION})')
            ctables = {r[0] for r in cconn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
            expected_c = {'continuity_meta', 'host_sessions', 'agent_state', 'checkpoints',
                          'emergency_snapshots', 'compaction_events'}
            missing_c = expected_c - ctables
            if missing_c:
                issues.append('CRITICAL: continuity tables missing: ' +
                              ', '.join(sorted(missing_c)))
            else:
                ok.append(f'All {len(expected_c)} continuity tables present')

            active_hosts = cconn.execute(
                "SELECT COUNT(*) AS c FROM host_sessions WHERE status = 'active'"
            ).fetchone()['c']
            root_agents = cconn.execute(
                "SELECT COUNT(*) AS c FROM agent_state WHERE agent_id = 'root'"
            ).fetchone()['c']
            subagents = cconn.execute(
                "SELECT COUNT(*) AS c FROM agent_state WHERE agent_id != 'root'"
            ).fetchone()['c']
            ok.append(f'{active_hosts} active host session(s); {root_agents} root and '
                      f'{subagents} subagent state(s)')
            post_count = cconn.execute(
                "SELECT COUNT(*) AS c FROM compaction_events WHERE phase = 'post'"
            ).fetchone()['c']
            ok.append(
                'Continuity metrics: '
                f'compactions={post_count}, '
                f'recoveries={int(_cmeta_get(cconn, "recovery_count") or 0)}, '
                f'hook_failures={int(_cmeta_get(cconn, "hook_failure_count") or 0)}, '
                f'duplicate_hooks={int(_cmeta_get(cconn, "duplicate_hook_suppressions") or 0)}, '
                f'promotion_retries={int(_cmeta_get(cconn, "promotion_retry_count") or 0)}'
            )

            duplicate_idem = []
            for table in ('checkpoints', 'emergency_snapshots', 'compaction_events'):
                rows = cconn.execute(
                    f"""SELECT idempotency_key, COUNT(*) AS c FROM {table}
                        WHERE idempotency_key IS NOT NULL
                        GROUP BY idempotency_key HAVING COUNT(*) > 1"""
                ).fetchall()
                duplicate_idem.extend(f'{table}:{r["idempotency_key"]}' for r in rows)
            if duplicate_idem:
                issues.append('CRITICAL: duplicate continuity idempotency keys: ' +
                              ', '.join(duplicate_idem[:10]))
            else:
                ok.append('Continuity idempotency keys are unique')

            bad_checksums = []
            bad_parents = []
            checkpoint_ids = set()
            for row in cconn.execute('SELECT * FROM checkpoints').fetchall():
                checkpoint_ids.add(row['checkpoint_id'])
                try:
                    _checkpoint_payload_from_row(row)
                except ValueError:
                    bad_checksums.append(row['checkpoint_id'])
                if row['parent_checkpoint_id']:
                    bad_parents.append((row['checkpoint_id'], row['parent_checkpoint_id']))
            bad_parents = [pair for pair in bad_parents if pair[1] not in checkpoint_ids]
            if bad_checksums:
                issues.append('CRITICAL: checkpoint checksum mismatch: ' +
                              ', '.join(bad_checksums[:10]) +
                              ' -- do not resume from it; restore continuity.sqlite.bak '
                              'or rebuild from a verified pending snapshot')
            else:
                ok.append(f'Checkpoint checksums valid ({len(checkpoint_ids)} checkpoint(s))')
            if bad_parents:
                issues.append('Checkpoint parent references missing: ' +
                              ', '.join(f'{a}->{b}' for a, b in bad_parents[:10]))

            states = cconn.execute('SELECT * FROM agent_state').fetchall()
            bad_ptrs = [r['last_checkpoint_id'] for r in states
                        if r['last_checkpoint_id'] and r['last_checkpoint_id'] not in checkpoint_ids]
            if bad_ptrs:
                issues.append('CRITICAL: agent state points to missing checkpoint(s): ' +
                              ', '.join(bad_ptrs[:10]))
            else:
                ok.append(f'Agent-state pointers valid ({len(states)} agent state(s))')
            pointed = {r['last_checkpoint_id'] for r in states if r['last_checkpoint_id']}
            abandoned_active = [
                r['checkpoint_id'] for r in cconn.execute(
                    "SELECT checkpoint_id FROM checkpoints WHERE status = 'active'"
                ).fetchall() if r['checkpoint_id'] not in pointed
            ]
            if abandoned_active:
                issues.append('Active checkpoint(s) are no longer owned by agent state: ' +
                              ', '.join(abandoned_active[:10]) +
                              ' -- validate, then mark superseded or abandoned')
            else:
                ok.append('No abandoned active checkpoints')
            overdue = [r for r in states if r['tool_calls_since_checkpoint'] >=
                       ccfg['max_tool_calls_without_checkpoint'] or r['checkpoint_due']]
            if overdue:
                issues.append(f'{len(overdue)} agent(s) reached the checkpoint tool-call limit')
            active_old = []
            for row in cconn.execute("SELECT checkpoint_id, updated_ts FROM checkpoints "
                                     "WHERE status = 'active'").fetchall():
                age = _age_hours(row['updated_ts'])
                if age is not None and age * 60 > ccfg['checkpoint_max_age_minutes']:
                    active_old.append(row['checkpoint_id'])
            if active_old:
                issues.append('Active checkpoint(s) exceed the age target: ' +
                              ', '.join(active_old[:10]))

            marker_errors = []
            sessions_dir = os.path.join(_continuity_runtime_dir(args.db_path), 'sessions')
            if os.path.isdir(sessions_dir):
                for root, _, names in os.walk(sessions_dir):
                    if 'resume_required.json' not in names:
                        continue
                    path = os.path.join(root, 'resume_required.json')
                    try:
                        marker = _read_json_file(path, 'resume marker')
                        state = cconn.execute(
                            'SELECT * FROM agent_state WHERE host_session_key = ? AND agent_id = ?',
                            (marker.get('host_session_key'), marker.get('agent_id'))
                        ).fetchone()
                        rel = os.path.relpath(path, db_dir)
                        if not state:
                            marker_errors.append(rel + ':missing-agent-state')
                            continue
                        if bool(marker.get('required')) != bool(state['resume_required']):
                            marker_errors.append(rel + ':resume-required')
                        if int(marker.get('generation') or 0) != int(
                                state['compaction_generation'] or 0):
                            marker_errors.append(rel + ':generation')
                        if marker.get('checkpoint_id') != state['last_checkpoint_id']:
                            marker_errors.append(rel + ':checkpoint-pointer')
                        if marker.get('checkpoint_id') and marker['checkpoint_id'] not in checkpoint_ids:
                            marker_errors.append(rel + ':missing-checkpoint')
                        current_json_path = os.path.join(root, 'current.json')
                        if not os.path.exists(current_json_path):
                            marker_errors.append(
                                os.path.relpath(current_json_path, db_dir) + ':missing'
                            )
                        else:
                            current_json = _read_json_file(
                                current_json_path, 'current projection JSON'
                            )
                            current_rel = os.path.relpath(current_json_path, db_dir)
                            comparisons = (
                                ('host_session_key', state['host_session_key']),
                                ('agent_id', state['agent_id']),
                                ('checkpoint_id', state['last_checkpoint_id']),
                                ('last_durable_step_id', state['last_durable_step_id']),
                            )
                            for field, expected in comparisons:
                                if current_json.get(field) != expected:
                                    marker_errors.append(current_rel + ':' + field)
                            if bool(current_json.get('resume_required')) != bool(
                                    state['resume_required']):
                                marker_errors.append(current_rel + ':resume-required')
                            if int(current_json.get('generation') or 0) != int(
                                    state['compaction_generation'] or 0):
                                marker_errors.append(current_rel + ':generation')
                    except ValueError:
                        marker_errors.append(os.path.relpath(path, db_dir) + ':invalid-json')
            if marker_errors:
                issues.append('Continuity projection inconsistency: ' +
                              ', '.join(marker_errors[:10]) +
                              ' -- run refresh_projections with the affected host, '
                              'host-session-id, and agent-id to regenerate all generated '
                              'projections from SQLite; do not edit them manually')
            else:
                ok.append('Resume markers and current.json files match agent state')

            generations = {}
            monotonic_errors = []
            compaction_rows = cconn.execute(
                """SELECT * FROM compaction_events
                   ORDER BY host_session_key, agent_id,
                            CAST(substr(compaction_event_id, 6) AS INTEGER)"""
            ).fetchall()
            pre_generations = set()
            pair_errors = []
            missing_semantic = []
            for row in compaction_rows:
                pair = (row['host_session_key'], row['agent_id'])
                previous = generations.get(pair, -1)
                if row['generation'] < previous:
                    monotonic_errors.append(row['compaction_event_id'])
                generations[pair] = max(previous, row['generation'])
                if row['phase'] == 'pre':
                    pre_generations.add((pair, row['generation']))
                elif row['phase'] == 'post' and (pair, row['generation'] - 1) not in pre_generations:
                    pair_errors.append(row['compaction_event_id'])
                if row['phase'] in ('pre', 'post') and not row['checkpoint_id']:
                    missing_semantic.append(row['compaction_event_id'])
            if monotonic_errors:
                issues.append('Compaction generation is not monotonic at: ' +
                              ', '.join(monotonic_errors[:10]) +
                              ' -- inspect or restore the continuity backup before '
                              'trusting recovery state')
            else:
                ok.append('Compaction generations are monotonic')
            if pair_errors:
                issues.append('Compaction post event(s) have no matching pre event: ' +
                              ', '.join(pair_errors[:10]))
            else:
                ok.append('Compaction pre/post pairing is consistent')
            if missing_semantic:
                issues.append('Semantic checkpoint was missing before compaction event(s): ' +
                              ', '.join(missing_semantic[:10]))

            pending_dir = os.path.join(_continuity_runtime_dir(args.db_path), 'pending')
            pending = [x for x in os.listdir(pending_dir) if x.endswith('.json')] \
                if os.path.isdir(pending_dir) else []
            if pending:
                issues.append(f'{len(pending)} pending emergency snapshot file(s) await import')
            else:
                ok.append('No pending emergency snapshot files')

            current_path = os.path.join(db_dir, 'CURRENT.md')
            current_text = None
            if os.path.exists(current_path):
                with open(current_path, encoding='utf-8') as f:
                    current_text = f.read()
                lines = len(current_text.splitlines())
                if lines > ccfg['current_max_lines'] or len(current_text) > ccfg['current_max_chars']:
                    issues.append(f'CURRENT.md exceeds budget ({lines} lines, '
                                  f'{len(current_text)} chars)')
                expected_hash = _cmeta_get(cconn, 'current_sha256')
                if expected_hash and hashlib.sha256(current_text.encode()).hexdigest() != expected_hash:
                    issues.append('CURRENT.md checksum does not match continuity metadata '
                                  '-- run refresh_projections for the current root owner; '
                                  'do not edit generated continuity projections manually')
                else:
                    ok.append(f'CURRENT.md checksum and budget OK ({lines} lines, '
                              f'{len(current_text)} chars)')
                current_agent = re.search(r'^- agent:\s*(\S+)\s*$', current_text,
                                          re.MULTILINE)
                if current_agent and current_agent.group(1) != 'root':
                    issues.append('CRITICAL: root CURRENT.md declares non-root ownership '
                                  '-- run refresh_projections for the current root owner')
            else:
                issues.append('CURRENT.md is missing -- run refresh_projections for the '
                              'current root owner')

            current_cp_id = _cmeta_get(cconn, 'current_checkpoint_id')
            if current_cp_id:
                owner = cconn.execute(
                    'SELECT * FROM checkpoints WHERE checkpoint_id = ?',
                    (current_cp_id,)
                ).fetchone()
                if not owner:
                    issues.append('CRITICAL: CURRENT.md metadata points to a missing checkpoint')
                elif owner['agent_id'] != 'root':
                    issues.append('CRITICAL: a subagent checkpoint owns root CURRENT.md')
                else:
                    root_state = cconn.execute(
                        'SELECT * FROM agent_state WHERE host_session_key = ? '
                        "AND agent_id = 'root'",
                        (owner['host_session_key'],)
                    ).fetchone()
                    if not root_state or root_state['last_checkpoint_id'] != current_cp_id:
                        issues.append('Root CURRENT.md owner disagrees with root agent state '
                                      '-- run refresh_projections for that root session')
                    elif current_text is not None:
                        field_patterns = {
                            'generation': r'^- generation:\s*(\d+)\s*$',
                            'checkpoint': r'^- checkpoint:\s*(\S+)\s*$',
                            'resume_required': r'^- resume_required:\s*(true|false)\s*$',
                            'last_durable_step': r'^- last_durable_step:\s*(\S+)\s*$',
                        }
                        parsed = {}
                        for field, pattern in field_patterns.items():
                            match = re.search(pattern, current_text, re.MULTILINE)
                            parsed[field] = match.group(1) if match else None
                        expected = {
                            'generation': str(root_state['compaction_generation']),
                            'checkpoint': str(root_state['last_checkpoint_id']),
                            'resume_required': str(bool(
                                root_state['resume_required'])).lower(),
                            'last_durable_step': str(
                                root_state['last_durable_step_id'] or 'none'),
                        }
                        mismatched = [
                            field for field in expected
                            if parsed.get(field) != expected[field]
                        ]
                        if mismatched:
                            issues.append('Root CURRENT.md fields disagree with SQLite: ' +
                                          ', '.join(mismatched) +
                                          ' -- run refresh_projections for that root session')
                        else:
                            ok.append('Root CURRENT.md ownership and projected fields are valid')
            sub_projection_errors = []
            for state in cconn.execute(
                "SELECT * FROM agent_state WHERE agent_id != 'root' "
                "AND last_checkpoint_id IS NOT NULL"
            ).fetchall():
                agent_path = os.path.join(
                    _continuity_runtime_dir(args.db_path), 'agents',
                    _safe_key(state['host_session_key'] + ':' + state['agent_id']) + '.md'
                )
                if not os.path.exists(agent_path):
                    sub_projection_errors.append(
                        state['host_session_key'] + ':' + state['agent_id']
                    )
            if sub_projection_errors:
                issues.append('Subagent projection(s) missing: ' +
                              ', '.join(sub_projection_errors[:10]))
            else:
                ok.append('Root and subagent projections do not conflict')

            if _has_table(conn, 'checkpoint_promotions'):
                orphan_promotions = []
                table_for = {'step': ('steps', 'step_id'), 'task': ('tasks', 'task_id'),
                             'decision': ('decisions', 'decision_id'),
                             'artifact': ('artifacts', 'artifact_id')}
                for p in conn.execute('SELECT * FROM checkpoint_promotions').fetchall():
                    if p['checkpoint_id'] not in checkpoint_ids:
                        orphan_promotions.append(f"{p['checkpoint_id']}:{p['item_key']}")
                        continue
                    table_col = table_for.get(p['kind'])
                    if not table_col or not conn.execute(
                        f'SELECT 1 FROM {table_col[0]} WHERE {table_col[1]} = ?',
                        (p['ref_id'],)
                    ).fetchone():
                        orphan_promotions.append(f"{p['kind']}:{p['ref_id']}")
                if orphan_promotions:
                    issues.append('CRITICAL: invalid promotion link(s): ' +
                                  ', '.join(orphan_promotions[:10]) +
                                  ' -- restore the missing durable row or retry the '
                                  'original idempotent promotion plan')
                else:
                    ok.append('Promotion ledger links are consistent')

            mode_warnings = []
            for path in (cpath, cpath + '.bak', sessions_dir,
                         os.path.join(_continuity_runtime_dir(args.db_path), 'pending')):
                if not os.path.exists(path) or os.name == 'nt':
                    continue
                mode = os.stat(path).st_mode & 0o777
                if mode & 0o077:
                    mode_warnings.append(f'{os.path.basename(path)}={oct(mode)}')
            if mode_warnings:
                issues.append('Runtime permissions are too broad: ' + ', '.join(mode_warnings))
            else:
                ok.append('Continuity runtime permissions are private')
            if os.path.exists(cpath + '.bak'):
                ok.append('Continuity backup continuity.sqlite.bak present')
            else:
                notices.append('No continuity backup yet (created on the next continuity write)')
            if os.path.exists(_lock_path(cpath)):
                if lock_held_by_other(cpath):
                    issues.append('Continuity lock file present -- another session may be writing')
                else:
                    ok.append('Current process owns the continuity write lock')

            retention = ccfg['checkpoint_retention_per_agent']
            excess = 0
            for row in cconn.execute(
                """SELECT host_session_key, agent_id, COUNT(*) AS c FROM checkpoints
                   GROUP BY host_session_key, agent_id HAVING COUNT(*) > ?""",
                (retention,)
            ).fetchall():
                excess += row['c'] - retention
            if excess:
                notices.append(f'{excess} superseded checkpoint(s) are beyond base retention; '
                               'cleanup must preserve markers, compaction links and promotions')
        except sqlite3.DatabaseError as e:
            issues.append(f'CRITICAL: continuity database could not be inspected: {e}')
        finally:
            if cconn is not None:
                _continuity_close(cconn, cpath, False, wrote_data=False)

    # Print results with required severity classes.
    print("=== Memory System Healthcheck ===")
    print()
    for item in ok:
        print(f"  [OK] {item}")
    for item in notices:
        print(f"  [NOTICE] {item}")
    criticals = [x for x in issues if x.startswith('CRITICAL:')]
    warnings = [x for x in issues if not x.startswith('CRITICAL:')]
    if issues:
        print()
        for item in warnings:
            print(f"  [WARNING] {item}")
        for item in criticals:
            print(f"  [CRITICAL] {item.removeprefix('CRITICAL:').strip()}")
        print(f"\n{len(issues)} issue(s) found.")
    else:
        print("\nAll clear -- no issues found.")


def _add_column_if_missing(conn, table, column, decl):
    if not _has_table(conn, table):
        return False
    if _has_column(conn, table, column):
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    return True


def cmd_migrate(conn, args):
    """Create/upgrade schema and stamp version metadata. Additive-only, idempotent."""
    current = _get_meta(conn, 'schema_version')

    before = {}
    for t in ('sessions', 'steps', 'tasks', 'decisions', 'artifacts'):
        if _has_table(conn, t):
            before[t] = conn.execute(f"SELECT COUNT(*) AS c FROM {t}").fetchone()['c']

    if (current == SCHEMA_VERSION and fts_available(conn) and
            _has_table(conn, 'checkpoint_promotions') and _index_schema_current(conn)):
        print(f"Already at schema v{SCHEMA_VERSION}. No migration needed.")
        stamped = _get_meta(conn, 'skill_version')
        if stamped != SKILL_VERSION:
            _set_meta(conn, 'skill_version', SKILL_VERSION)
            conn.commit()
            print(f"Skill version stamp refreshed: {stamped} -> {SKILL_VERSION} "
                  f"(no schema change).")
        return

    print(f"Migrating from v{current or '1'} to v{SCHEMA_VERSION}...")

    crossing_schema_6 = current != SCHEMA_VERSION
    if crossing_schema_6 and not getattr(args, '_upgrade_backup_taken', False):
        prior_skill = _get_meta(conn, 'skill_version') or ''
        if prior_skill.startswith('6.'):
            backup = args.db_path + '.pre-v6.0.2.bak'
        else:
            backup = args.db_path + '.pre-v6.bak'
        _write_upgrade_backup(
            args.db_path, backup, getattr(args, 'force_backup', False)
        )

    # Ensure every table exists (idempotent; CREATE ... IF NOT EXISTS throughout).
    conn.executescript(DEFAULT_SCHEMA)

    # v4: additive columns on pre-v4 tables
    added = []
    for table in ('steps', 'tasks', 'decisions', 'artifacts'):
        if _add_column_if_missing(conn, table, 'tags', 'TEXT'):
            added.append(f'{table}.tags')
    if added:
        print(f"  added columns: {', '.join(added)}")

    # v5: retry-safe cross-plane promotion ledger. No existing row is rewritten.
    had_promotions = _has_table(conn, 'checkpoint_promotions')
    conn.executescript(PROMOTION_SCHEMA)
    if not had_promotions:
        print('  added table: checkpoint_promotions')

    # v6.0.2: durable INDEX ownership. This is intentionally outside DEFAULT_SCHEMA.
    had_index_schema = _index_schema_current(conn)
    _install_index_schema_v6(conn)
    if not had_index_schema:
        print('  added INDEX schema: 3 tables and 21 dirty triggers')
    migrated_snapshot = _migrate_existing_index_snapshot(conn, args.db_path)
    if migrated_snapshot:
        print('  preserved meaningful State Snapshot from existing INDEX.md')
    _mark_index_dirty(conn, 'schema6:migration')

    config_result = ensure_index_config_policy(
        os.path.dirname(args.db_path), adopt=False, backup=crossing_schema_6,
        force_backup=getattr(args, 'force_backup', False),
    )
    if config_result['changed']:
        print('  installed INDEX policy defaults: 100 / 120 / 150')

    # v4: FTS5 index (optional — absence degrades to tier 0, never fails migration)
    if _ensure_fts(conn):
        conn.execute("DELETE FROM mem_fts")
        n = 0
        for kind in FTS_KINDS:
            for r in _fts_rows_for(conn, kind):
                conn.execute(
                    "INSERT INTO mem_fts (kind, ref_id, summary, details, tags, extra) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (kind, r['rid'], r['summary'] or '', r['details'] or '',
                     r['tags'] or '', r['extra'] or '')
                )
                n += 1
        print(f"  built FTS5 index: {n} row(s)")
    else:
        print("  FTS5 not available in this Python -- staying at tier 0 (LIKE). "
              "Nothing else changes.")

    now_utc = utc_now()
    _set_meta(conn, 'schema_version', SCHEMA_VERSION)
    _set_meta(conn, 'created_utc', _get_meta(conn, 'created_utc') or now_utc)
    _set_meta(conn, 'skill_version', SKILL_VERSION)
    _set_meta(conn, 'timestamp_policy', 'db=UTC, markdown=local+offset')

    conn.commit()

    after = {}
    for t in ('sessions', 'steps', 'tasks', 'decisions', 'artifacts'):
        after[t] = conn.execute(f"SELECT COUNT(*) AS c FROM {t}").fetchone()['c']
    for t, n in sorted(before.items()):
        flag = 'OK' if after.get(t) == n else f'CHANGED ({n} -> {after.get(t)})'
        print(f"  {t}: {after.get(t)} row(s) [{flag}]")

    print(f"Migration complete. Now at schema v{SCHEMA_VERSION}.")


def _table_counts(conn, tables):
    return {
        table: conn.execute(f'SELECT COUNT(*) AS c FROM {table}').fetchone()['c']
        for table in tables if _has_table(conn, table)
    }


def _vector_identity_digest(conn):
    if not _has_table(conn, 'embeddings'):
        return {'count': 0, 'sha256': hashlib.sha256(b'').hexdigest()}
    digest = hashlib.sha256()
    rows = conn.execute(
        'SELECT kind, ref_id, model, dim, vec FROM embeddings '
        'ORDER BY kind, ref_id, model'
    ).fetchall()
    for row in rows:
        for field in ('kind', 'ref_id', 'model', 'dim'):
            digest.update(str(row[field]).encode('utf-8'))
            digest.update(b'\0')
        digest.update(bytes(row['vec']))
        digest.update(b'\0')
    return {'count': len(rows), 'sha256': digest.hexdigest()}


def _write_upgrade_backup(source, target, force=False):
    if not os.path.exists(source) or os.path.getsize(source) == 0:
        print(f'No existing database content to back up: {source}')
        return False
    if os.path.exists(target) and not force:
        print(f'Backup already exists: {target} (preserved; use --force-backup to replace)')
        return False
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    fd, staged = tempfile.mkstemp(prefix='.' + os.path.basename(target) + '.', dir=parent)
    os.close(fd)
    try:
        source_conn = sqlite3.connect(source, timeout=10.0)
        target_conn = sqlite3.connect(staged)
        try:
            source_conn.backup(target_conn)
        finally:
            target_conn.close()
            source_conn.close()
        try:
            os.chmod(staged, 0o600)
        except OSError:
            pass
        os.replace(staged, target)
    finally:
        if os.path.exists(staged):
            os.remove(staged)
    print(f'Backup written: {target}')
    return True


def cmd_upgrade(conn, args):
    """Backup-first additive upgrade to v6.0.2/schema 6/INDEX format 2."""
    prev_schema = _get_meta(conn, 'schema_version') or '1'
    prev_skill = _get_meta(conn, 'skill_version') or ''
    db_dir = os.path.dirname(args.db_path)
    cpath = continuity_db_path(args.db_path)
    continuity_schema = None
    continuity_skill = None
    continuity_counts_before = {}
    if os.path.exists(cpath):
        try:
            ctest = _open_continuity_db(
                cpath, direct_io=False, create=False, write=False
            )
            continuity_schema = _cmeta_get(ctest, 'schema_version')
            continuity_skill = _cmeta_get(ctest, 'skill_version')
            continuity_counts_before = _table_counts(
                ctest, ('host_sessions', 'agent_state', 'checkpoints',
                        'emergency_snapshots', 'compaction_events')
            )
            _finish_continuity_db(ctest, wrote_data=False)
        except Exception:  # noqa: BLE001
            continuity_schema = None
            continuity_skill = None

    config_values = read_config_block(db_dir, 'continuity')
    config_current = all(key in config_values for key in CONTINUITY_DEFAULTS)
    boot_path = os.path.join(db_dir, 'BOOT.md')
    try:
        with open(boot_path, encoding='utf-8') as f:
            boot_current = '## Critical Continuity Contract (v6)' in f.read()
    except OSError:
        boot_current = False
    projection_current = (
        _index_schema_current(conn) and
        projection_freshness(conn, args.db_path)['trusted']
    )
    current_index_policy = index_config(db_dir)
    index_parse_ok = not current_index_policy['warnings']
    adopt_requested = bool(getattr(args, 'adopt_index_defaults', False))
    expected_index_defaults = {
        'index_target_lines': str(INDEX_TARGET_LINES_DEFAULT),
        'index_review_lines': str(INDEX_REVIEW_LINES_DEFAULT),
        'index_max_lines': str(INDEX_MAX_LINES_DEFAULT),
    }
    adopt_needed = adopt_requested and any(
        current_index_policy['raw'].get(key) != value
        for key, value in expected_index_defaults.items()
    )
    already_current = (
        prev_schema == SCHEMA_VERSION and prev_skill == SKILL_VERSION and
        fts_available(conn) and _has_table(conn, 'checkpoint_promotions') and
        continuity_schema == CONTINUITY_SCHEMA_VERSION and
        continuity_skill == SKILL_VERSION and config_current and boot_current and
        _index_schema_current(conn) and projection_current and index_parse_ok and
        not adopt_needed
    )
    if already_current:
        args._no_write = True
        print(f'Project Memory v{SKILL_VERSION} is already current; no backup, '
              'maintenance step, metadata write, config write, snapshot migration, '
              'or projection write was performed.')
        print('\nRead-only verification healthcheck:')
        cmd_healthcheck(conn, args)
        return

    # Keep ordinary rolling backups byte-for-byte when they predate this patch.
    if os.path.exists(args.db_path + '.bak'):
        _conn_meta.setdefault(id(conn), {})['backed_up'] = True

    patch_upgrade = prev_skill.startswith('6.') and prev_skill != SKILL_VERSION
    if patch_upgrade:
        durable_backup = args.db_path + '.pre-v6.0.2.bak'
        continuity_backup = cpath + '.pre-v6.0.2.bak'
        _write_upgrade_backup(
            args.db_path, durable_backup, getattr(args, 'force_backup', False)
        )
        if os.path.exists(cpath):
            if not acquire_lock(cpath):
                print('[upgrade] continuity database is busy; patch backup was not '
                      'taken. Retry when the other writer finishes.', file=sys.stderr)
                sys.exit(2)
            try:
                _write_upgrade_backup(
                    cpath, continuity_backup, getattr(args, 'force_backup', False)
                )
            finally:
                release_lock(cpath)
        backup_label = os.path.basename(durable_backup)
    else:
        durable_backup = f'{args.db_path}.pre-v6.bak'
        _write_upgrade_backup(
            args.db_path, durable_backup, getattr(args, 'force_backup', False)
        )
        backup_label = os.path.basename(durable_backup)

    args._upgrade_backup_taken = True
    config_policy = current_index_policy
    config_will_change = (
        adopt_needed or
        not any(config_policy['present'].values()) or
        not config_current
    )
    config_backup = os.path.join(db_dir, 'config.yaml.pre-v6.0.2.bak')
    config_path = os.path.join(db_dir, 'config.yaml')
    if config_will_change and os.path.exists(config_path):
        if getattr(args, 'force_backup', False) or not os.path.exists(config_backup):
            shutil.copy2(config_path, config_backup)
            print(f'Backup written: {config_backup}')

    durable_tables = ('sessions', 'steps', 'tasks', 'decisions', 'artifacts',
                      'files', 'embeddings', 'checkpoint_promotions')
    durable_counts_before = _table_counts(conn, durable_tables)
    vectors_before = _vector_identity_digest(conn)

    cmd_migrate(conn, args)
    policy_change = ensure_index_config_policy(
        db_dir, adopt=adopt_needed,
        backup=config_will_change, force_backup=getattr(args, 'force_backup', False),
    )
    if adopt_needed:
        print(f"INDEX policy defaults adopted: old={policy_change['old']} "
              f"new={policy_change['new']}")
    elif adopt_requested:
        print('INDEX policy already uses 100 / 120 / 150; no config rewrite needed.')
    if fts_available(conn):
        n_fts = conn.execute('SELECT COUNT(*) AS c FROM mem_fts').fetchone()['c']
        n_base = sum(len(_fts_rows_for(conn, kind)) for kind in FTS_KINDS)
        if n_fts != n_base:
            cmd_reindex_fts(conn, args)
        else:
            print(f'FTS5 already in sync ({n_fts} rows); rebuild not required.')

    config_changed = ensure_continuity_config(db_dir)
    boot_changed = ensure_boot_continuity_contract(db_dir)
    cconn, cpath, clocked, cfg = _continuity_open(args, write=True, create=True)
    if cconn is None:
        print('[upgrade] continuity database could not be locked; durable migration is '
              'safe but the upgrade is incomplete. Retry upgrade.', file=sys.stderr)
        sys.exit(2)
    wrote_c = False
    try:
        _cmeta_set(cconn, 'schema_version', CONTINUITY_SCHEMA_VERSION)
        _cmeta_set(cconn, 'skill_version', SKILL_VERSION)
        _cmeta_set(cconn, 'recovery_count', _cmeta_get(cconn, 'recovery_count') or 0)
        _cmeta_set(cconn, 'hook_failure_count', _cmeta_get(cconn, 'hook_failure_count') or 0)
        _cmeta_set(cconn, 'duplicate_hook_suppressions',
                   _cmeta_get(cconn, 'duplicate_hook_suppressions') or 0)
        cconn.commit()
        wrote_c = True
    finally:
        _continuity_close(cconn, cpath, clocked, wrote_data=wrote_c)
    print(f'Continuity plane ready: schema v{CONTINUITY_SCHEMA_VERSION} at {cpath}')
    if config_changed:
        print('Added missing continuity defaults to config.yaml without overwriting values.')
    if boot_changed:
        print('Added the critical continuity contract to BOOT.md.')

    # Exactly one maintenance step records either the full architecture upgrade or
    # this patch. It is deliberately left unembedded; existing vector identities and
    # BLOB bytes must not change and no automatic embedding rebuild is allowed.
    session_id = _ensure_open_session_for_promotion(conn)
    step_id = _next_id(conn, 'steps', 'step_id', 'STEP-')
    action = 'Patched' if patch_upgrade else 'Upgraded'
    summary = f'{action} Project Memory to v{SKILL_VERSION} durable INDEX projection'
    details = (
        f'Additive durable schema v{prev_schema} -> v{SCHEMA_VERSION}; INDEX format '
        f'{INDEX_FORMAT_VERSION}; continuity '
        f'schema {continuity_schema or "not-initialised"} -> '
        f'v{CONTINUITY_SCHEMA_VERSION}. Backup: {backup_label}. '
        f'Pre-existing durable counts: {durable_counts_before}; '
        f'pre-existing continuity counts: {continuity_counts_before}; '
        f'vectors before: {vectors_before}.'
    )
    tags = normalize_tags('maintenance,upgrade,continuity,compaction,memory')
    conn.execute("""
        INSERT INTO steps (step_id, ts, session_id, type, summary, details, tags)
        VALUES (?, ?, ?, 'maintenance', ?, ?, ?)
    """, (step_id, utc_now(), session_id, summary, details, tags))
    _fts_upsert(conn, 'steps', step_id, summary, details, tags, '')
    conn.commit()
    _append_changelog_entry(args.db_path, step_id, session_id, 'maintenance', summary)
    print(f'Logged {step_id} [maintenance] {summary}')

    # Synchronize every per-session projection, leaving the most recently updated
    # root state as the final root CURRENT.md owner.
    cconn, cpath, clocked, cfg = _continuity_open(args, write=True, create=False)
    if cconn is not None:
        wrote_c = False
        try:
            # Preserve the pre-upgrade recency ordering before synchronizing the
            # durable pointer.  Giving every row the same updated timestamp would
            # make host-session-key ordering, rather than real activity, choose the
            # final root CURRENT.md owner.
            states = cconn.execute(
                """SELECT host_session_key, agent_id FROM agent_state
                   ORDER BY CASE WHEN agent_id = 'root' THEN 1 ELSE 0 END,
                            updated_ts, host_session_key, agent_id"""
            ).fetchall()
            cconn.execute(
                'UPDATE agent_state SET last_durable_step_id = ?',
                (step_id,)
            )
            cconn.commit()
            if states:
                for state in states:
                    _refresh_agent_projections_warn(
                        conn, cconn, args.db_path, state['host_session_key'],
                        state['agent_id'], cfg
                    )
            else:
                current = _initial_current_text(step_id)
                atomic_write_text(os.path.join(db_dir, 'CURRENT.md'), current)
                _cmeta_set(cconn, 'current_checkpoint_id', '')
                _cmeta_set(cconn, 'current_sha256', hashlib.sha256(
                    current.encode('utf-8')).hexdigest())
            cconn.commit()
            wrote_c = True
        finally:
            _continuity_close(cconn, cpath, clocked, wrote_data=wrote_c)

    durable_counts_after = _table_counts(conn, durable_tables)
    vectors_after = _vector_identity_digest(conn)
    cverify = _open_continuity_db(cpath, direct_io=False, create=False, write=False)
    try:
        continuity_counts_after = _table_counts(
            cverify, ('host_sessions', 'agent_state', 'checkpoints',
                      'emergency_snapshots', 'compaction_events')
        )
    finally:
        _finish_continuity_db(cverify, wrote_data=False)
    print(f'\nUpgrade complete: helper v{SKILL_VERSION}, durable schema '
          f'v{SCHEMA_VERSION}, continuity schema v{CONTINUITY_SCHEMA_VERSION}.')
    print(f'Durable row counts before: {durable_counts_before}')
    print(f'Durable row counts after:  {durable_counts_after}')
    print(f'Row counts before: {durable_counts_before}')
    print(f'Row counts after:  {durable_counts_after}')
    print(f'Continuity row counts before: {continuity_counts_before}')
    print(f'Continuity row counts after:  {continuity_counts_after}')
    print(f'Embedding identity before: {vectors_before}')
    print(f'Embedding identity after:  {vectors_after}')
    if vectors_before != vectors_after:
        print('[upgrade] CRITICAL: embedding identity changed unexpectedly.', file=sys.stderr)
        sys.exit(7)
    args._deferred_healthcheck = True


# ── Main ───────────────────────────────────────────────────────────────────

COMMANDS = {
    'boot': cmd_boot,
    'version': cmd_version,
    'new_session': cmd_new_session,
    'end_session': cmd_end_session,
    'next_step': cmd_next_step,
    'next_task': cmd_next_task,
    'next_decision': cmd_next_decision,
    'next_artifact': cmd_next_artifact,
    'add_step': cmd_add_step,
    'upsert_task': cmd_upsert_task,
    'upsert_decision': cmd_upsert_decision,
    'upsert_artifact': cmd_upsert_artifact,
    'search': cmd_search,
    'check_files': cmd_check_files,
    'rebuild_index': cmd_rebuild_index,
    'refresh_index': cmd_refresh_index,
    'set_index_snapshot': cmd_set_index_snapshot,
    'set_index_policy': cmd_set_index_policy,
    'status': cmd_status,
    'healthcheck': cmd_healthcheck,
    'migrate': cmd_migrate,
    'upgrade': cmd_upgrade,
    'reindex_fts': cmd_reindex_fts,
    'probe_embeddings': cmd_probe_embeddings,
    'reindex_embeddings': cmd_reindex_embeddings,
    'pending_vectors': cmd_pending_vectors,
    'store_vectors': cmd_store_vectors,
    'close_orphans': cmd_close_orphans,
    'set_meta': cmd_set_meta,
    'checkpoint': cmd_checkpoint,
    'resume': cmd_resume,
    'compaction_event': cmd_compaction_event,
    'promote_checkpoint': cmd_promote_checkpoint,
    'continuity_status': cmd_continuity_status,
    'continuity_tick': cmd_continuity_tick,
    'adapter_heartbeat': cmd_adapter_heartbeat,
    'refresh_projections': cmd_refresh_projections,
}

WRITE_COMMANDS = {'new_session', 'end_session', 'add_step', 'upsert_task',
                  'upsert_decision', 'upsert_artifact', 'migrate', 'upgrade',
                  'reindex_fts', 'reindex_embeddings', 'probe_embeddings',
                  'store_vectors', 'close_orphans', 'set_meta',
                  'promote_checkpoint', 'refresh_index', 'set_index_snapshot',
                  'set_index_policy'}

# These commands represent a meaningful durable save. Once their durable DB
# writeback has succeeded they reset the semantic-gap counter; a resume marker is
# cleared only if this generation's capsule was read first.
DURABLE_SAVE_COMMANDS = {'add_step', 'upsert_task', 'upsert_decision',
                         'upsert_artifact', 'promote_checkpoint',
                         'set_index_snapshot'}


def build_parser():
    parser = argparse.ArgumentParser(description='Project Memory DB Helper v6')
    parser.add_argument('--direct-io', dest='direct_io', action='store_true', default=None,
                        help='Operate on the real DB with WAL journaling instead of '
                             'copy-operate-writeback. Use on a host with real file '
                             'access; the sandbox-safe copy path is the default. '
                             'Also settable via MEMORY_DIRECT_IO=1.')
    parser.add_argument('db_path', help='Path to memory.sqlite')
    subparsers = parser.add_subparsers(dest='command', required=True)

    boot_p = subparsers.add_parser('boot')
    boot_p.add_argument('--boot-load-steps', type=int, default=None)
    boot_p.add_argument('--no-repair-index', action='store_true')

    version_p = subparsers.add_parser('version')
    version_p.add_argument('--host')
    subparsers.add_parser('new_session')

    end_p = subparsers.add_parser('end_session')
    end_p.add_argument('--summary-path')
    end_p.add_argument('--snapshot-from-json')

    subparsers.add_parser('next_step')
    subparsers.add_parser('next_task')
    subparsers.add_parser('next_decision')
    subparsers.add_parser('next_artifact')

    step_p = subparsers.add_parser('add_step')
    step_p.add_argument('--type', required=True)
    step_p.add_argument('--summary', required=True)
    step_p.add_argument('--details')
    step_p.add_argument('--files')
    step_p.add_argument('--task')
    step_p.add_argument('--decision')
    step_p.add_argument('--tags', help='3-6 comma-separated topic words/synonyms')

    task_p = subparsers.add_parser('upsert_task')
    task_p.add_argument('--id')
    task_p.add_argument('--status', required=True)
    task_p.add_argument('--summary', required=True)
    task_p.add_argument('--tags')
    task_p.add_argument('--index-visibility', choices=['auto', 'pinned', 'hidden'])
    task_p.add_argument('--index-group')

    dec_p = subparsers.add_parser('upsert_decision')
    dec_p.add_argument('--id')
    dec_p.add_argument('--status', required=True)
    dec_p.add_argument('--summary', required=True)
    dec_p.add_argument('--rationale')
    dec_p.add_argument('--tags')
    dec_p.add_argument('--index-visibility', choices=['auto', 'pinned', 'hidden'])
    dec_p.add_argument('--index-group')

    art_p = subparsers.add_parser('upsert_artifact')
    art_p.add_argument('--id')
    art_p.add_argument('--path', required=True)
    art_p.add_argument('--description')
    art_p.add_argument('--tags')
    art_p.add_argument('--index-visibility', choices=['auto', 'pinned', 'hidden'])
    art_p.add_argument('--index-group')

    search_p = subparsers.add_parser('search')
    search_p.add_argument('query')
    search_p.add_argument('--limit', type=int, default=20)
    search_p.add_argument('--in', dest='scope', default='all',
                          choices=['all', 'steps', 'tasks', 'decisions', 'artifacts'])
    search_p.add_argument('--tier', default='auto',
                          choices=['auto', 'fts', 'like', 'vector'])
    search_p.add_argument('--query-vector', dest='query_vector',
                          help='Path to a ferry JSON carrying a pre-computed "query" '
                               'vector (for sandboxed agents; no network call is made)')

    subparsers.add_parser('check_files')
    subparsers.add_parser('close_orphans')
    subparsers.add_parser('rebuild_index')
    refresh_index_p = subparsers.add_parser('refresh_index')
    refresh_index_p.add_argument('--force', action='store_true')
    refresh_index_p.add_argument('--quiet', action='store_true')

    snapshot_p = subparsers.add_parser('set_index_snapshot')
    snapshot_group = snapshot_p.add_mutually_exclusive_group(required=True)
    snapshot_group.add_argument('--from-json')
    snapshot_group.add_argument('--clear', action='store_true')

    policy_p = subparsers.add_parser('set_index_policy')
    policy_p.add_argument('--kind', required=True,
                          choices=['task', 'decision', 'artifact'])
    policy_p.add_argument('--id', required=True)
    policy_p.add_argument('--visibility', choices=['auto', 'pinned', 'hidden'])
    policy_group = policy_p.add_mutually_exclusive_group()
    policy_group.add_argument('--group')
    policy_group.add_argument('--clear-group', action='store_true')
    status_p = subparsers.add_parser('status')
    status_p.add_argument('--host')
    health_p = subparsers.add_parser('healthcheck')
    health_p.add_argument('--repair-index', action='store_true')
    migrate_p = subparsers.add_parser('migrate')
    migrate_p.add_argument('--force-backup', action='store_true')

    up_p = subparsers.add_parser('upgrade')
    up_p.add_argument('--force-backup', action='store_true',
                      help='Overwrite an existing .pre-vN.bak')
    up_p.add_argument('--adopt-index-defaults', action='store_true')

    subparsers.add_parser('reindex_fts')

    probe_p = subparsers.add_parser('probe_embeddings')
    probe_p.add_argument('--force', action='store_true',
                         help='Probe even when embeddings.mode is off')

    reidx_p = subparsers.add_parser('reindex_embeddings')
    reidx_p.add_argument('--batch', type=int, default=16)

    pend_p = subparsers.add_parser('pending_vectors')
    pend_p.add_argument('--model', help='Override the configured embedding model')
    pend_p.add_argument('--limit', type=int, default=None,
                        help='Return at most N rows (ferry in batches)')

    store_p = subparsers.add_parser('store_vectors')
    store_p.add_argument('--from-json', dest='from_json', required=True,
                         help=f'Ferry file, conventionally project_memory/{FERRY_DEFAULT}')
    store_p.add_argument('--keep', action='store_true',
                         help='Do not delete the ferry file afterwards')

    meta_p = subparsers.add_parser('set_meta')
    meta_p.add_argument('key')
    meta_p.add_argument('value')

    def add_identity_options(p, include_turn=False):
        p.add_argument('--host')
        p.add_argument('--host-session-id')
        if include_turn:
            p.add_argument('--host-turn-id')
        p.add_argument('--agent-id')
        p.add_argument('--agent-type')
        p.add_argument('--model')

    checkpoint_p = subparsers.add_parser('checkpoint')
    checkpoint_p.add_argument('--from-json', required=True)
    checkpoint_p.add_argument('--trigger', required=True)
    checkpoint_p.add_argument('--idempotency-key')
    add_identity_options(checkpoint_p, include_turn=True)

    resume_p = subparsers.add_parser('resume')
    add_identity_options(resume_p)
    resume_p.add_argument('--format', choices=['markdown', 'json'], default='markdown')
    resume_p.add_argument('--max-chars', type=int)

    compact_p = subparsers.add_parser('compaction_event')
    compact_p.add_argument('--phase', required=True,
                           choices=['pre', 'post', 'recovered'])
    compact_p.add_argument('--trigger', required=True,
                           choices=['manual', 'auto', 'unknown'])
    compact_p.add_argument('--from-json', required=True)
    compact_p.add_argument('--compact-summary-file')
    compact_p.add_argument('--idempotency-key')
    add_identity_options(compact_p)

    promote_p = subparsers.add_parser('promote_checkpoint')
    promote_p.add_argument('--from-json', required=True)
    add_identity_options(promote_p)

    status_p = subparsers.add_parser('continuity_status')
    add_identity_options(status_p)

    tick_p = subparsers.add_parser('continuity_tick')
    add_identity_options(tick_p)
    tick_p.add_argument('--count', type=int, default=1)
    tick_p.add_argument('--hook-failure', action='store_true')

    heartbeat_p = subparsers.add_parser('adapter_heartbeat')
    add_identity_options(heartbeat_p)
    heartbeat_p.add_argument('--hook-event', required=True)
    heartbeat_p.add_argument('--capabilities', required=True)

    refresh_p = subparsers.add_parser('refresh_projections')
    add_identity_options(refresh_p)

    return parser


def execute_command(args):
    """Shared CLI/MCP command executor with durable-first projection finalization."""
    direct = direct_io_enabled(getattr(args, 'direct_io', None) or None)
    args._direct_io = direct

    durable_command = args.command in WRITE_COMMANDS
    conditional_repair = (
        (args.command == 'boot' and not getattr(args, 'no_repair_index', False)) or
        (args.command == 'healthcheck' and getattr(args, 'repair_index', False))
    )
    lock_token = None
    if durable_command or conditional_repair:
        lock_token = acquire_lock(args.db_path)
        if durable_command and not lock_token:
            sys.exit(2)
        if conditional_repair and not lock_token:
            args._index_repair_lock_busy = True
    if lock_token:
        if direct:
            preserve_rolling = (
                args.command == 'upgrade' and os.path.exists(args.db_path + '.bak')
            )
            if not preserve_rolling:
                backup_before_write(args.db_path)

    result = {
        'command': args.command,
        'ok': True,
        'durable_committed': False,
        'projection': None,
    }
    conn = get_conn(args.db_path, direct_io=direct)
    wrote_data = False
    try:
        # Downgrade guard: never write with a script older than the DB schema.
        if durable_command and db_is_newer_than_script(conn):
            print(f"[downgrade guard] This DB is schema "
                  f"v{_get_meta(conn, 'schema_version')} but this script only "
                  f"understands v{SCHEMA_VERSION}. Refusing to write. Update "
                  f"project_memory/scripts/memory_db.py from the installed skill "
                  f"(read commands still work).", file=sys.stderr)
            sys.exit(5)

        # Boot must repair before it reports whether INDEX is trusted. Healthcheck
        # repairs only when explicitly requested. A busy lock stays fail-open/read-only.
        if conditional_repair and lock_token and _index_schema_current(conn):
            freshness = projection_freshness(conn, args.db_path)
            if not freshness['trusted']:
                try:
                    projection = refresh_index_projection(
                        conn, args, repaired=(args.command == 'boot')
                    )
                    _checkpoint(conn)
                    wrote_data = True
                    args._index_repaired = True
                    args._projection_result = projection
                    result['projection'] = projection
                    if args.command == 'healthcheck':
                        print(f"[REPAIRED] INDEX projection refreshed to revision "
                              f"{projection['source_revision']}")
                except ProjectionRefreshError as error:
                    args._index_repair_error = str(error)

        COMMANDS[args.command](conn, args)

        if durable_command and not getattr(args, '_no_write', False):
            # Phase A: authoritative SQLite must be durable before INDEX is attempted.
            _checkpoint(conn)
            wrote_data = True
            result['durable_committed'] = True

            if _index_schema_current(conn):
                try:
                    if args.command == 'refresh_index':
                        projection = getattr(args, '_projection_result', None)
                    else:
                        freshness = projection_freshness(conn, args.db_path)
                        projection = (
                            _projection_result_from_state(freshness['state'])
                            if freshness['trusted'] else
                            refresh_index_projection(conn, args)
                        )
                    result['projection'] = projection
                    # Phase C: persist the post-file clean marker.
                    _checkpoint(conn)
                except ProjectionRefreshError as error:
                    _checkpoint(conn)
                    state = _index_projection_state(conn)
                    recovery = (
                        f"{sys.executable} {os.path.abspath(__file__)} "
                        f"{os.path.abspath(args.db_path)} refresh_index"
                    )
                    result['projection'] = {
                        'ok': False, 'status': 'stale',
                        'source_revision': state['source_revision'] if state else None,
                        'projected_revision': state['projected_revision'] if state else None,
                        'error': _clip(redact_text(str(error)), 500),
                        'recovery_command': 'refresh_index',
                    }
                    if args.command == 'refresh_index':
                        result['ok'] = False
                        raise
                    print('[projection] WARNING: durable write committed, but INDEX.md '
                          f'refresh failed: {error}', file=sys.stderr)
                    print('projection_status: stale', file=sys.stderr)
                    print(f'Recovery: {recovery}', file=sys.stderr)

            if args.command in DURABLE_SAVE_COMMANDS:
                _continuity_after_durable_save(conn, args)
        elif getattr(args, '_projection_result', None) and result['projection'] is None:
            result['projection'] = args._projection_result

        if getattr(args, '_deferred_healthcheck', False):
            print('\nPost-upgrade healthcheck:')
            cmd_healthcheck(conn, args)
    finally:
        finish_conn(conn, wrote_data=wrote_data)
        if lock_token:
            release_lock(args.db_path, lock_token)
    return result


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        execute_command(args)
    except ProjectionRefreshError:
        sys.exit(8)


if __name__ == '__main__':
    main()
