#!/usr/bin/env python3
"""
Project Memory DB Helper v4 — importable library + thin CLI for all SQLite operations.

Usage:
  python memory_db.py <db_path> <command> [options]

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
`main()` is a thin argparse layer. The v5 MCP server imports this module directly.
"""

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone


SCHEMA_VERSION = '4'
SKILL_VERSION = '5.5'
LOCK_STALE_SECONDS = 600  # 10 minutes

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


# ── Write lock (protects against concurrent sessions clobbering the DB) ────

def _lock_path(db_path):
    return db_path + '.lock'


def acquire_lock(db_path):
    """Create an exclusive lock file. Stale locks (>10 min) are cleared automatically."""
    lock = _lock_path(db_path)
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"pid={os.getpid()} ts={utc_now()}\n".encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(lock)
            except OSError:
                continue  # lock vanished between checks; retry
            if age > LOCK_STALE_SECONDS:
                try:
                    os.remove(lock)
                except OSError:
                    pass
                continue
            print(f"[lock] Write blocked: {lock} is held by another process "
                  f"(age {int(age)}s). Another chat session may be writing to this "
                  f"memory right now. If you are sure none is, delete the lock file "
                  f"and retry.", file=sys.stderr)
            return False
    return False


def release_lock(db_path):
    try:
        os.remove(_lock_path(db_path))
    except OSError:
        pass


def lock_held_by_other(db_path):
    """True when a live lock file belongs to some other process."""
    lock = _lock_path(db_path)
    try:
        age = time.time() - os.path.getmtime(lock)
    except OSError:
        return False
    if age > LOCK_STALE_SECONDS:
        return False
    try:
        with open(lock) as f:
            m = re.search(r'pid=(\d+)', f.read())
        if m and int(m.group(1)) == os.getpid():
            return False
    except OSError:
        pass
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
            conn.execute('PRAGMA wal_checkpoint(PASSIVE)')
        except sqlite3.DatabaseError:
            pass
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
    with open(tmp, 'rb') as src:
        data = src.read()
    with open(original, 'wb') as dst:
        dst.write(data)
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
                conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except sqlite3.DatabaseError as e:
            print(f"[direct-io] WARNING: checkpoint failed: {e}", file=sys.stderr)
        conn.close()
        # After close, a truncated -wal/-shm may linger; leaving them invites the
        # same staleness hazard for the next reader.
        clear_stray_journals(original, 'after direct close', only_empty=True)
        return

    conn.close()
    if wrote_data and original and tmp:
        # Safety net: refresh .bak with the pre-write state before overwriting.
        # Skipped when a checkpoint already captured the pre-write state.
        if not meta.get('backed_up') and os.path.exists(original) and os.path.getsize(original) > 0:
            try:
                shutil.copy2(original, original + '.bak')
            except OSError as e:
                print(f"[backup] WARNING: could not update .bak: {e}", file=sys.stderr)
        with open(tmp, 'rb') as src:
            data = src.read()
        with open(original, 'wb') as dst:
            dst.write(data)
        # The file we just replaced must not be left with someone else's journal
        # describing its previous contents.
        clear_stray_journals(original, 'after writeback')
    if tmp and os.path.exists(tmp):
        os.remove(tmp)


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
    'INDEX.md', 'TASKS.md', 'DECISIONS.md', 'CHANGELOG.md',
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


# ── INDEX validation (shared by boot + healthcheck) ────────────────────────

_LATEST_SECTION_RE = re.compile(r'^##\s+Latest\s*$(.*?)(?=^##\s|\Z)', re.MULTILINE | re.DOTALL)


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

    # INDEX validation
    index_path = os.path.join(db_dir, 'INDEX.md')
    if not os.path.exists(index_path):
        print("\nWARNING: INDEX.md is missing -- run the Rebuild Rule (rebuild_index).")
    else:
        issues = _index_pointer_issues(conn, index_path)
        if issues:
            print()
            for i in issues:
                print(f"WARNING: {i}")
            print("-> INDEX out of sync with DB: run the Rebuild Rule (rebuild_index).")
        else:
            print("\nINDEX pointers OK.")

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


def cmd_rebuild_index(conn, args):
    """Output data for INDEX.md rebuild."""
    now_local = local_now()
    session = conn.execute(
        "SELECT session_id FROM sessions ORDER BY start_ts DESC LIMIT 1"
    ).fetchone()
    last_step = _last_step_id(conn)

    tasks = conn.execute(
        "SELECT task_id, status, summary, last_step_id FROM tasks "
        "WHERE status IN ('in_progress', 'pending') ORDER BY updated_ts DESC"
    ).fetchall()

    done_tasks = conn.execute(
        "SELECT task_id, status, summary, last_step_id FROM tasks "
        "WHERE status = 'completed' ORDER BY updated_ts DESC LIMIT 5"
    ).fetchall()

    decisions = conn.execute(
        "SELECT decision_id, status, summary, last_step_id FROM decisions "
        "ORDER BY updated_ts DESC LIMIT 10"
    ).fetchall()

    artifacts = conn.execute(
        "SELECT artifact_id, path, description FROM artifacts "
        "ORDER BY updated_ts DESC LIMIT 10"
    ).fetchall()

    print(f"<!-- GENERATED: do not hand-edit. last_generated: {now_local} -->")
    print("# Project Index")
    print()
    print("## State Snapshot")
    print("- (rebuilt from DB -- update with current project state)")
    print()
    print("## Active Tasks")
    if tasks:
        for t in tasks:
            icon = '⏳' if t['status'] == 'in_progress' else '\U0001f4cb'
            print(f"- {icon} {t['task_id']} {t['summary']} (last_step: {t['last_step_id'] or 'none'})")
    else:
        print("(none)")
    if done_tasks:
        for t in done_tasks:
            print(f"- ✅ {t['task_id']} {t['summary']} (last_step: {t['last_step_id'] or 'none'})")
    print()
    print("## Decisions")
    if decisions:
        for d in decisions:
            icon = '✅' if d['status'] == 'accepted' else '\U0001f504'
            print(f"- {icon} {d['decision_id']} {d['summary']} (last_step: {d['last_step_id'] or 'none'})")
    else:
        print("(none)")
    print()
    if artifacts:
        print("## Artifacts")
        for a in artifacts:
            desc = f" -- {a['description']}" if a['description'] else ""
            print(f"- {a['artifact_id']} `{a['path']}`{desc}")
        print()
    print("## Latest")
    print(f"- last_session: {session['session_id'] if session else 'none'}")
    print(f"- last_step: {last_step or 'none'}")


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


def cmd_healthcheck(conn, args):
    """Run a full healthcheck on the memory system (budgets read from config.yaml)."""
    issues = []
    ok = []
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
                'meta', 'embeddings'}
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

    # 5. INDEX.md (budget is read from config.yaml -- not hardcoded)
    index_budget = read_config_int(db_dir, 'index_max_lines', 60)
    index_path = os.path.join(db_dir, 'INDEX.md')
    if os.path.exists(index_path):
        with open(index_path) as f:
            content = f.read()
        line_count = len(content.splitlines())
        ok.append(f"INDEX.md exists ({line_count} lines, budget {index_budget})")
        if line_count > index_budget:
            issues.append(f"INDEX.md exceeds budget: {line_count} lines (max {index_budget}) "
                          f"-- compress per Context Budget rules")
        pointer_issues = _index_pointer_issues(conn, index_path)
        if pointer_issues:
            issues.extend(pointer_issues)
        else:
            ok.append("INDEX pointers match DB")
    else:
        issues.append("INDEX.md is missing")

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

    # Print results
    print("=== Memory System Healthcheck ===")
    print()
    for item in ok:
        print(f"  ✅ {item}")
    if issues:
        print()
        for item in issues:
            print(f"  ⚠️  {item}")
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

    if current == SCHEMA_VERSION and fts_available(conn):
        print(f"Already at schema v{SCHEMA_VERSION}. No migration needed.")
        stamped = _get_meta(conn, 'skill_version')
        if stamped != SKILL_VERSION:
            _set_meta(conn, 'skill_version', SKILL_VERSION)
            conn.commit()
            print(f"Skill version stamp refreshed: {stamped} -> {SKILL_VERSION} "
                  f"(no schema change).")
        return

    print(f"Migrating from v{current or '1'} to v{SCHEMA_VERSION}...")

    # Ensure every table exists (idempotent; CREATE ... IF NOT EXISTS throughout).
    conn.executescript(DEFAULT_SCHEMA)

    # v4: additive columns on pre-v4 tables
    added = []
    for table in ('steps', 'tasks', 'decisions', 'artifacts'):
        if _add_column_if_missing(conn, table, 'tags', 'TEXT'):
            added.append(f'{table}.tags')
    if added:
        print(f"  added columns: {', '.join(added)}")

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


def cmd_upgrade(conn, args):
    """One-shot folder upgrade: versioned backup -> migrate -> reindex_fts -> report.

    The script file itself is replaced by the caller (the agent copies the bundled
    memory_db.py over project_memory/scripts/memory_db.py first) — a running script
    cannot reliably overwrite itself on every platform.
    """
    prev = _get_meta(conn, 'schema_version') or '1'
    already_current = (prev == SCHEMA_VERSION and fts_available(conn))
    bak = f"{args.db_path}.pre-v{SCHEMA_VERSION}.bak"
    if os.path.exists(args.db_path) and os.path.getsize(args.db_path) > 0:
        if os.path.exists(bak) and not getattr(args, 'force_backup', False):
            print(f"Backup already exists: {bak} (keeping the original pre-upgrade copy)")
        else:
            shutil.copy2(args.db_path, bak)
            print(f"Backup written: {bak}")
    else:
        print("No existing DB content to back up (fresh folder).")

    counts_before = {}
    for t in ('sessions', 'steps', 'tasks', 'decisions', 'artifacts'):
        if _has_table(conn, t):
            counts_before[t] = conn.execute(f"SELECT COUNT(*) AS c FROM {t}").fetchone()['c']

    cmd_migrate(conn, args)
    if fts_available(conn):
        cmd_reindex_fts(conn, args)

    if already_current:
        print(f"\nNothing to upgrade: already at v{SCHEMA_VERSION}.")
        return

    # Log the upgrade as a maintenance step when a session is open
    session = conn.execute(
        "SELECT session_id FROM sessions WHERE end_ts IS NULL ORDER BY start_ts DESC LIMIT 1"
    ).fetchone()
    if session:
        step_id = _next_id(conn, 'steps', 'step_id', 'STEP-')
        summary = f"Upgraded project memory v{prev} -> v{SCHEMA_VERSION}"
        details = (f"Additive migration. Backup: {os.path.basename(bak)}. "
                   f"Row counts before: {counts_before}")
        tags = normalize_tags('maintenance,upgrade,migration,schema,memory')
        conn.execute("""
            INSERT INTO steps (step_id, ts, session_id, type, summary, details, tags)
            VALUES (?, ?, ?, 'maintenance', ?, ?, ?)
        """, (step_id, utc_now(), session['session_id'], summary, details, tags))
        _fts_upsert(conn, 'steps', step_id, summary, details, tags, '')
        conn.commit()
        print(f"Logged {step_id} [maintenance] {summary}")
    else:
        print("No open session -- skipped the maintenance step "
              "(run new_session first if you want it logged).")

    total = conn.execute("SELECT COUNT(*) AS c FROM steps").fetchone()['c']
    print(f"\nUpgrade complete: v{prev} -> v{SCHEMA_VERSION}. "
          f"All {counts_before.get('steps', 0)} pre-existing step(s) intact "
          f"({total} total now).")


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
}

WRITE_COMMANDS = {'new_session', 'end_session', 'add_step', 'upsert_task',
                  'upsert_decision', 'upsert_artifact', 'migrate', 'upgrade',
                  'reindex_fts', 'reindex_embeddings', 'probe_embeddings',
                  'store_vectors', 'close_orphans', 'set_meta'}


def build_parser():
    parser = argparse.ArgumentParser(description='Project Memory DB Helper v4')
    parser.add_argument('--direct-io', dest='direct_io', action='store_true', default=None,
                        help='Operate on the real DB with WAL journaling instead of '
                             'copy-operate-writeback. Use on a host with real file '
                             'access; the sandbox-safe copy path is the default. '
                             'Also settable via MEMORY_DIRECT_IO=1.')
    parser.add_argument('db_path', help='Path to memory.sqlite')
    subparsers = parser.add_subparsers(dest='command', required=True)

    boot_p = subparsers.add_parser('boot')
    boot_p.add_argument('--boot-load-steps', type=int, default=None)

    subparsers.add_parser('version')
    subparsers.add_parser('new_session')

    end_p = subparsers.add_parser('end_session')
    end_p.add_argument('--summary-path')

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

    dec_p = subparsers.add_parser('upsert_decision')
    dec_p.add_argument('--id')
    dec_p.add_argument('--status', required=True)
    dec_p.add_argument('--summary', required=True)
    dec_p.add_argument('--rationale')
    dec_p.add_argument('--tags')

    art_p = subparsers.add_parser('upsert_artifact')
    art_p.add_argument('--id')
    art_p.add_argument('--path', required=True)
    art_p.add_argument('--description')
    art_p.add_argument('--tags')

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
    subparsers.add_parser('status')
    subparsers.add_parser('healthcheck')
    subparsers.add_parser('migrate')

    up_p = subparsers.add_parser('upgrade')
    up_p.add_argument('--force-backup', action='store_true',
                      help='Overwrite an existing .pre-vN.bak')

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

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    direct = direct_io_enabled(getattr(args, 'direct_io', None) or None)

    locked = False
    if args.command in WRITE_COMMANDS:
        # The lock is taken in BOTH modes: it is the only thing serialising a
        # host-side server against a CLI process using copy-writeback.
        if not acquire_lock(args.db_path):
            sys.exit(2)
        locked = True
        if direct:
            backup_before_write(args.db_path)

    conn = get_conn(args.db_path, direct_io=direct)
    try:
        # Downgrade guard: never write with a script older than the DB schema.
        if args.command in WRITE_COMMANDS and db_is_newer_than_script(conn):
            print(f"[downgrade guard] This DB is schema "
                  f"v{_get_meta(conn, 'schema_version')} but this script only "
                  f"understands v{SCHEMA_VERSION}. Refusing to write. Update "
                  f"project_memory/scripts/memory_db.py from the installed skill "
                  f"(read commands still work).", file=sys.stderr)
            sys.exit(5)
        COMMANDS[args.command](conn, args)
    finally:
        finish_conn(conn, wrote_data=(args.command in WRITE_COMMANDS))
        if locked:
            release_lock(args.db_path)


if __name__ == '__main__':
    main()
