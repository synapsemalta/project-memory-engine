# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Backup-first bridge for recognized pre-6 durable layouts, never release-name guesses.

Only setup calls this module, after explicit quiescence. It uses the shipped schema
definitions, not code from the old project. API 1/2 own the subsequent migrations.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import uuid

from .system import SetupError, digest, plain, read_json, write_json

JOURNAL = 'setup-legacy-schema.json'
BASE = {
    'sessions': {'session_id', 'start_ts', 'end_ts', 'summary_path'},
    'steps': {'step_id', 'ts', 'session_id', 'type', 'summary', 'details',
              'files_changed', 'related_task_id', 'related_decision_id'},
    'tasks': {'task_id', 'status', 'summary', 'last_step_id', 'updated_ts'},
    'decisions': {'decision_id', 'status', 'summary', 'rationale', 'last_step_id', 'updated_ts'},
    'artifacts': {'artifact_id', 'path', 'description', 'last_step_id', 'updated_ts'},
    'files': {'path', 'last_hash', 'last_seen_ts'},
}
OPTIONAL = {'meta': {'key', 'value'},
            'embeddings': {'kind', 'ref_id', 'model', 'dim', 'vec', 'updated_ts'}}
META_CHANGED = {'schema_version', 'skill_version'}
CONTINUITY_COLUMNS = {
    'continuity_meta': ['key', 'value'],
    'host_sessions': ['compaction_generation', 'created_ts', 'host', 'host_session_id', 'host_session_key', 'model', 'project_session_id', 'status', 'updated_ts'],
    'agent_state': ['agent_id', 'agent_type', 'checkpoint_due', 'compaction_generation', 'host_session_key', 'last_checkpoint_id', 'last_durable_step_id', 'recovered_generation', 'resume_read_generation', 'resume_required', 'tool_calls_since_checkpoint', 'updated_ts'],
    'checkpoints': ['agent_id', 'checkpoint_id', 'created_ts', 'generation', 'host_session_key', 'idempotency_key', 'last_durable_step_id', 'parent_checkpoint_id', 'payload_json', 'payload_sha256', 'status', 'trigger', 'updated_ts'],
    'emergency_snapshots': ['agent_id', 'checkpoint_id', 'created_ts', 'host_session_key', 'idempotency_key', 'payload_json', 'payload_sha256', 'phase', 'snapshot_id', 'trigger'],
    'compaction_events': ['agent_id', 'checkpoint_id', 'compaction_event_id', 'created_ts', 'generation', 'host_session_key', 'idempotency_key', 'phase', 'snapshot_id', 'trigger', 'vendor_summary_redacted', 'vendor_summary_sha256'],
}



def quote(name):
    return '"' + name.replace('"', '""') + '"'


def connect(path, write=False):
    path = plain(path)
    conn = sqlite3.connect(path.as_uri() + ('?mode=rw' if write else '?mode=ro'), uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    return conn


def columns(conn, table):
    return [r['name'] for r in conn.execute('PRAGMA table_info(' + quote(table) + ')')]


def metadata(conn, table='meta'):
    return dict(conn.execute('SELECT key,value FROM ' + quote(table))) if columns(conn, table) else {}


def inspect(memory):
    """Read-only shape/schema admission. Missing old version stamps are not fresh stores."""
    db = plain(memory / 'memory.sqlite')
    if not db.is_file():
        raise SetupError('UNKNOWN_MEMORY_FORMAT', 'This memory folder has no recognized SQLite store.',
                         'Keep the folder intact. Its format needs inspection before migration.')
    with contextlib.closing(connect(db)) as conn:
        meta = metadata(conn)
        schema = meta.get('schema_version')
        if schema not in {None, '', '1', '2', '3', '4', '5', '6', '7', '8'}:
            raise SetupError('UNSUPPORTED_SCHEMA', f'This database format is not supported: {schema}.',
                             'Use a setup version that supports this format; no migration was applied.')
        if schema in {'6', '7', '8'}:
            return {'schema': schema, 'legacy_bridge': False}
        for table, required in BASE.items():
            if not required <= set(columns(conn, table)):
                raise SetupError('UNKNOWN_MEMORY_FORMAT', f'The older database has an unfamiliar {table} layout.',
                                 'Preserve this memory folder for a format review. Setup will not guess or replace it.')
        primary = {'sessions':'session_id','steps':'step_id','tasks':'task_id','decisions':'decision_id','artifacts':'artifact_id','files':'path'}
        for table, key in primary.items():
            info=list(conn.execute('PRAGMA table_info('+quote(table)+')'))
            if [r['name'] for r in info if r['pk']] != [key]:
                raise SetupError('UNKNOWN_MEMORY_FORMAT', f'The older {table} identifiers are not uniquely keyed.')
        for table, required in OPTIONAL.items():
            present = set(columns(conn, table))
            if present and not required <= present:
                raise SetupError('UNKNOWN_MEMORY_FORMAT', f'The older database has an unfamiliar {table} layout.')
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'pm_%' LIMIT 1").fetchone():
            raise SetupError('LEGACY_SCHEMA_CONFLICT', 'Newer memory structures conflict with the older schema stamp.')
        if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or conn.execute('PRAGMA foreign_key_check').fetchone():
            raise SetupError('MEMORY_INTEGRITY', 'The older database needs repair before migration.')
    cdb = plain(memory / 'runtime/continuity.sqlite')
    if cdb.exists():
        with contextlib.closing(connect(cdb)) as conn:
            for table, expected in CONTINUITY_COLUMNS.items():
                if not set(expected) <= set(columns(conn, table)):
                    raise SetupError('LEGACY_PAIR_CONFLICT', f'The continuity {table} layout is unfamiliar.')
            if metadata(conn, 'continuity_meta').get('schema_version') != '1':
                raise SetupError('LEGACY_PAIR_CONFLICT', 'The continuity store does not match this older memory format.')
            if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise SetupError('MEMORY_INTEGRITY', 'The continuity store needs repair before migration.')
    return {'schema': schema or 'unversioned', 'legacy_bridge': True,
            'continuity_schema': '1' if cdb.exists() else None,
            'route': ['recognized legacy layout', '6/1', '7/2', '8/3']}


def fingerprint(conn, original=None):
    """Hash every original column/row, including unknown extensions and vector bytes.

    Derived FTS tables may be rebuilt. Only the two documented version stamps are
    excluded from metadata; caller-defined metadata remains part of preservation.
    """
    tables = original or {r[0]: {'columns': columns(conn, r[0])} for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'mem_fts%' ORDER BY name")}
    result = {}
    for table, entry in tables.items():
        selected = entry['columns']
        rows = conn.execute('SELECT ' + ','.join(quote(x) for x in selected) + ' FROM ' + quote(table))
        values = []
        for row in rows:
            if table == 'meta' and row['key'] in META_CHANGED | {'pm_setup_legacy_bridge'}:
                continue
            values.append(json.dumps([{'blob_hex':v.hex()} if isinstance(v, bytes) else v for v in row],
                                     ensure_ascii=False, separators=(',', ':')))
        result[table] = {'columns': selected, 'rows': len(values),
                         'sha256': hashlib.sha256('\n'.join(sorted(values)).encode()).hexdigest()}
    return result


def script(conn, sql):
    # sqlite3.executescript commits an existing transaction. Keep this bridge atomic.
    pending = ''
    for line in sql.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            conn.execute(pending); pending = ''
    if pending.strip():
        conn.execute(pending)


def transform(conn, memory, legacy, bridge_id):
    script(conn, legacy.DEFAULT_SCHEMA)
    for table in ('steps', 'tasks', 'decisions', 'artifacts'):
        if 'tags' not in columns(conn, table):
            conn.execute('ALTER TABLE ' + table + ' ADD COLUMN tags TEXT')
    script(conn, legacy.PROMOTION_SCHEMA)
    script(conn, legacy.INDEX_SCHEMA_V6)
    legacy._migrate_existing_index_snapshot(conn, str(memory / 'memory.sqlite'))
    for key, value in [('schema_version', '6'), ('pm_setup_legacy_bridge', bridge_id)]:
        conn.execute('INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)', (key, value))
    if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or conn.execute('PRAGMA foreign_key_check').fetchone():
        raise SetupError('MIGRATION_INTEGRITY', 'The older-format migration failed its integrity check.')


def bridge(package, project, legacy):
    """Trial, preserve and transactionally bridge <=5 to 6; retry the same journal."""
    memory = plain(project / 'project_memory')
    journal_path = plain(memory / 'runtime' / JOURNAL)
    state = read_json(journal_path)
    package_sha = digest(package / 'SOURCE-MANIFEST.json')
    if os.name == 'nt':
        # Same private-location checks as the later paired-store updater.
        from importlib.util import spec_from_file_location, module_from_spec
        spec = spec_from_file_location('legacy_setup_fs', package/'codex-skills-folder/project-memory/scripts/memory_v62_fs.py')
        fs = module_from_spec(spec); spec.loader.exec_module(fs)
        for p in (memory, memory/'memory.sqlite', memory/'runtime', memory/'runtime/continuity.sqlite'):
            if p.exists(): fs.validate_private(p, directory=p.is_dir())
    if state:
        if state.get('complete'):
            return state
        if state.get('project') != str(project) or state.get('package_sha256') != package_sha:
            raise SetupError('MIGRATION_IDENTITY', 'An unfinished older-format migration needs its original setup package.')
        audit = plain(Path(state['audit']))
        if audit.parent != memory / 'upgrade-audits':
            raise SetupError('MIGRATION_IDENTITY', 'The migration backup location has changed.')
    else:
        observed = inspect(memory)
        if not observed['legacy_bridge']:
            return None
        bridge_id = str(uuid.uuid4())
        audit = plain(memory / 'upgrade-audits' / ('legacy-' + bridge_id))
        audit.mkdir(parents=True, mode=0o700)
        state = {'format':1, 'project':str(project), 'package_sha256':package_sha,
                 'bridge_id':bridge_id, 'audit':str(audit), 'from':observed,
                 'complete':False, 'state':'backing_up', 'pair':[]}
        write_json(journal_path, state)

    dbs = [memory / 'memory.sqlite']
    cdb = memory / 'runtime/continuity.sqlite'
    if cdb.exists():
        dbs.append(cdb)
    with contextlib.ExitStack() as stack:
        locks = [stack.enter_context(contextlib.closing(connect(p, True))) for p in dbs]
        for conn in locks:
            conn.execute('BEGIN IMMEDIATE')
        if state['state'] == 'backing_up':
            # No data has changed in this state. Incomplete backup files are replaced
            # only here; the complete, verified pair is recorded before transformation.
            pair = []
            for path, guard, label in zip(dbs, locks, ('durable', 'continuity')):
                dest = plain(audit / (label + '.sqlite'))
                with contextlib.closing(connect(path)) as src, contextlib.closing(sqlite3.connect(dest)) as backup:
                    src.backup(backup)
                if os.name == 'nt':
                    fs.sync_file(dest)
                else:
                    os.chmod(dest, 0o600)
                    with dest.open('rb') as stream: os.fsync(stream.fileno())
                with contextlib.closing(connect(dest)) as backup:
                    before = fingerprint(guard)
                    if fingerprint(backup) != before or backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                        raise SetupError('BACKUP_FAILED', 'The original memory backup could not be verified.')
                pair.append({'path':str(path), 'backup':str(dest), 'sha256':digest(dest), 'before':before})
            # Keep every prior helper and configuration. These private backups never
            # become part of the distributed installer or uploaded test evidence.
            for name in ('scripts', 'config.yaml', 'INDEX.md', 'BOOT.md', 'SKILL.md', 'schema.sql'):
                src = plain(memory / name); dest = audit / 'prior-files' / name
                if src.is_dir():
                    for p in src.rglob('*'): plain(p)
                    shutil.copytree(src, dest, dirs_exist_ok=True)
                elif src.is_file():
                    dest.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, dest)
            state.update(pair=pair, state='backed_up')
            if os.name != 'nt':
                fd=os.open(audit, os.O_RDONLY)
                try: os.fsync(fd)
                finally: os.close(fd)
            write_json(journal_path, state)
        if len(state['pair']) != len(dbs):
            raise SetupError('MIGRATION_CHANGED', 'The memory pair changed since the migration started.')
        for item, path, conn in zip(state['pair'], dbs, locks):
            backup = plain(Path(item['backup']))
            if item['path'] != str(path) or backup.parent != audit or digest(backup) != item['sha256'] or fingerprint(conn, item['before']) != item['before']:
                raise SetupError('MIGRATION_CHANGED', 'Memory or its verified backup changed; automatic resume was refused.')
        marker = metadata(locks[0]).get('pm_setup_legacy_bridge')
        if marker not in {None, state['bridge_id']}:
            raise SetupError('MIGRATION_IDENTITY', 'The database belongs to a different migration.')
        if marker is None:
            # Run exactly the same transformation on the backup copy first.
            trial = audit / 'trial' / 'project_memory'; trial.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(state['pair'][0]['backup']), trial / 'memory.sqlite')
            index = memory / 'INDEX.md'
            if index.is_file(): shutil.copy2(index, trial / 'INDEX.md')
            with contextlib.closing(connect(trial / 'memory.sqlite', True)) as conn:
                conn.execute('BEGIN IMMEDIATE')
                transform(conn, trial, legacy, state['bridge_id'])
                if fingerprint(conn, state['pair'][0]['before']) != state['pair'][0]['before']:
                    raise SetupError('PRESERVATION_FAILED', 'The trial changed original memory records.')
                conn.commit()
            transform(locks[0], memory, legacy, state['bridge_id'])
        if metadata(locks[0]).get('schema_version') != '6':
            raise SetupError('MIGRATION_CHANGED', 'The intermediate database format is unexpected.')
        for item, conn in zip(state['pair'], locks):
            if fingerprint(conn, item['before']) != item['before']:
                raise SetupError('PRESERVATION_FAILED', 'Original memory records did not pass preservation checks.')
        locks[0].commit()
        for conn in locks[1:]: conn.rollback()
    state.update(state='complete', complete=True, trial_verified=True,
                 original_columns_and_rows_preserved=True, existing_vectors_preserved=True,
                 original_config_and_index_unchanged=True, to_schema='6')
    write_json(journal_path, state)
    write_json(audit / 'MIGRATION-REPORT.json', state)
    return state
