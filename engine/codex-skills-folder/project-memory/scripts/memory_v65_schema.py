# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Explicit additive continuity extension for the 6.5 M1 candidate.

Only an already-authorized write path may call ensure(). It never commits the
caller's transaction, changes core schema numbers, or opens a database itself.
Later milestones may extend this unreleased feature schema with their own tests.
"""
from __future__ import annotations

FEATURE_VERSION = 1
DDL = (
    "CREATE TABLE IF NOT EXISTS pm65_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS pm65_watch (
        watch_key TEXT PRIMARY KEY, project_id TEXT NOT NULL, store_epoch TEXT NOT NULL,
        host_session_key TEXT NOT NULL, agent_id TEXT NOT NULL, task_run_id TEXT NOT NULL,
        state_json TEXT NOT NULL, updated_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS pm65_checkpoint_requests (
        request_id TEXT PRIMARY KEY, watch_key TEXT NOT NULL REFERENCES pm65_watch(watch_key),
        operation_id TEXT NOT NULL UNIQUE, state TEXT NOT NULL
          CHECK(state IN ('requested','delivered','saved','verified','overdue','overtaken')),
        context_generation INTEGER NOT NULL, active_request_json TEXT NOT NULL,
        checkpoint_id TEXT REFERENCES checkpoints(checkpoint_id) ON DELETE RESTRICT,
        payload_sha256 TEXT, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS pm65_one_open_request
        ON pm65_checkpoint_requests(watch_key)
        WHERE state IN ('requested','delivered','saved','overdue')""",
    """CREATE TABLE IF NOT EXISTS pm65_event_dedupe (
        watch_key TEXT NOT NULL REFERENCES pm65_watch(watch_key),
        event_id TEXT NOT NULL, event_sha256 TEXT NOT NULL, observed_ms INTEGER NOT NULL,
        PRIMARY KEY(watch_key,event_id))""",
    """CREATE TABLE IF NOT EXISTS pm65_host_fingerprints (
        watch_key TEXT PRIMARY KEY REFERENCES pm65_watch(watch_key),
        fingerprint_sha256 TEXT NOT NULL, fingerprint_json TEXT NOT NULL,
        observed_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS pm65_host_observations (
        watch_key TEXT NOT NULL REFERENCES pm65_watch(watch_key),
        event_id TEXT NOT NULL, event_name TEXT NOT NULL, observed_ms INTEGER NOT NULL,
        metadata_json TEXT NOT NULL, PRIMARY KEY(watch_key,event_id))""",
    """CREATE TABLE IF NOT EXISTS pm65_compat_evidence (
        fingerprint_sha256 TEXT NOT NULL, capability TEXT NOT NULL,
        evidence_key TEXT NOT NULL, state TEXT NOT NULL, evidence_json TEXT NOT NULL,
        observed_ms INTEGER NOT NULL,
        PRIMARY KEY(fingerprint_sha256,capability,evidence_key))""",
    """CREATE INDEX IF NOT EXISTS pm65_evidence_fingerprint_time
        ON pm65_compat_evidence(fingerprint_sha256,capability,observed_ms DESC)""",
    """CREATE INDEX IF NOT EXISTS pm65_evidence_capability_time
        ON pm65_compat_evidence(capability,observed_ms DESC)""",
    """CREATE TABLE IF NOT EXISTS pm65_compaction_episodes (
        episode_id TEXT PRIMARY KEY,
        watch_key TEXT NOT NULL REFERENCES pm65_watch(watch_key),
        seq INTEGER NOT NULL CHECK(seq>0), state TEXT NOT NULL
          CHECK(state IN ('pending','confirmed','recovering','recovered','not_completed','blocked','unconfirmed_stale')),
        episode_json TEXT NOT NULL, reset_operation_id TEXT NOT NULL UNIQUE,
        reset_request_json TEXT, reset_receipt_id TEXT,
        created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
        UNIQUE(watch_key,seq))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS pm65_one_pending_episode
        ON pm65_compaction_episodes(watch_key) WHERE state='pending'""",
    """CREATE INDEX IF NOT EXISTS pm65_episode_reset_pending
        ON pm65_compaction_episodes(watch_key,seq)
        WHERE reset_receipt_id IS NULL AND state IN ('confirmed','recovering')""",
    """CREATE TABLE IF NOT EXISTS pm65_episode_event_dedupe (
        watch_key TEXT NOT NULL REFERENCES pm65_watch(watch_key),
        event_id TEXT NOT NULL,event_sha256 TEXT NOT NULL,
        observed_generation INTEGER NOT NULL,observed_ms INTEGER NOT NULL,
        PRIMARY KEY(watch_key,event_id))""",
    """CREATE TABLE IF NOT EXISTS pm65_recovery_ledger (
        recovery_id TEXT PRIMARY KEY, watch_key TEXT NOT NULL REFERENCES pm65_watch(watch_key),
        episode_id TEXT NOT NULL UNIQUE REFERENCES pm65_compaction_episodes(episode_id),
        context_generation INTEGER NOT NULL CHECK(context_generation>=0),
        state TEXT NOT NULL CHECK(state IN ('open','prepared','ended','superseded')),
        allowance_json TEXT NOT NULL, allowance_revision INTEGER NOT NULL CHECK(allowance_revision>=0),
        charged_bytes INTEGER NOT NULL CHECK(charged_bytes>=0),
        reserved_bytes INTEGER NOT NULL CHECK(reserved_bytes>=0),
        core_fallback_used INTEGER NOT NULL CHECK(core_fallback_used IN (0,1)),
        close_evidence_json TEXT, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
        UNIQUE(watch_key,context_generation))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS pm65_one_open_recovery
        ON pm65_recovery_ledger(watch_key) WHERE state='open'""",
    """CREATE TABLE IF NOT EXISTS pm65_recovery_deliveries (
        delivery_id TEXT PRIMARY KEY,
        recovery_id TEXT NOT NULL REFERENCES pm65_recovery_ledger(recovery_id),
        operation TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('card','tool')),
        state TEXT NOT NULL CHECK(state IN ('reserved','accounted','cancelled')),
        payload_limit INTEGER NOT NULL CHECK(payload_limit>=0),
        overhead_bytes INTEGER NOT NULL CHECK(overhead_bytes IN (200,600)),
        payload_bytes INTEGER CHECK(payload_bytes>=0), payload_sha256 TEXT,
        content_refs_json TEXT, cancellation_reason TEXT,
        created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS pm65_recovery_delivery_state
        ON pm65_recovery_deliveries(recovery_id,state)""",
    """CREATE TABLE IF NOT EXISTS pm65_recovery_framing (
        delivery_id TEXT PRIMARY KEY REFERENCES pm65_recovery_deliveries(delivery_id),
        framing_bytes INTEGER NOT NULL CHECK(framing_bytes BETWEEN 600 AND 65536))""",
    """CREATE TABLE IF NOT EXISTS pm65_recovery_content (
        recovery_id TEXT NOT NULL REFERENCES pm65_recovery_ledger(recovery_id),
        content_key TEXT NOT NULL, content_ref_json TEXT NOT NULL,
        delivery_id TEXT NOT NULL REFERENCES pm65_recovery_deliveries(delivery_id),
        PRIMARY KEY(recovery_id,content_key))""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_checkpoints (
        checkpoint_id TEXT PRIMARY KEY REFERENCES checkpoints(checkpoint_id),
        project_id TEXT NOT NULL, store_epoch TEXT NOT NULL, task_run_id TEXT NOT NULL,
        host_session_key TEXT NOT NULL, agent_id TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL, context_generation INTEGER NOT NULL CHECK(context_generation>=0),
        active_request_json TEXT NOT NULL, scope_sha256 TEXT NOT NULL,
        verified_ms INTEGER NOT NULL, verification_basis TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS pm65_consolidation_checkpoint_task
        ON pm65_consolidation_checkpoints(task_run_id,checkpoint_id)""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_items (
        origin_key TEXT PRIMARY KEY,
        checkpoint_id TEXT NOT NULL REFERENCES pm65_consolidation_checkpoints(checkpoint_id),
        field TEXT NOT NULL, entry_sha256 TEXT NOT NULL, entry_json TEXT NOT NULL,
        occurrences INTEGER NOT NULL CHECK(occurrences>0),
        category TEXT NOT NULL CHECK(category IN ('candidate','transient')),
        disposition TEXT NOT NULL CHECK(disposition IN
          ('undecided','kept_provisional','rejected','superseded','conflict','planned','promoted','read_back','transient')),
        decision_revision INTEGER NOT NULL DEFAULT 0 CHECK(decision_revision>=0),
        decision_json TEXT, batch_operation_id TEXT, record_refs_json TEXT,
        created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS pm65_consolidation_item_checkpoint
        ON pm65_consolidation_items(checkpoint_id,category,disposition)""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_decisions (
        origin_key TEXT NOT NULL REFERENCES pm65_consolidation_items(origin_key),
        revision INTEGER NOT NULL CHECK(revision>0), operation_id TEXT NOT NULL,
        disposition TEXT NOT NULL, decision_json TEXT NOT NULL, decided_ms INTEGER NOT NULL,
        PRIMARY KEY(origin_key,revision), UNIQUE(origin_key,operation_id))""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_anchors (
        anchor_id TEXT PRIMARY KEY REFERENCES checkpoints(checkpoint_id),
        project_id TEXT NOT NULL, store_epoch TEXT NOT NULL, task_run_id TEXT NOT NULL,
        host_session_key TEXT NOT NULL, agent_id TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL, context_generation INTEGER NOT NULL,
        active_request_json TEXT NOT NULL, operation_id TEXT NOT NULL,
        provenance_sha256 TEXT NOT NULL, created_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_anchor_items (
        anchor_id TEXT NOT NULL REFERENCES pm65_consolidation_anchors(anchor_id),
        origin_key TEXT NOT NULL REFERENCES pm65_consolidation_items(origin_key),
        origin_decision_revision INTEGER NOT NULL,
        PRIMARY KEY(anchor_id,origin_key))""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_anchor_policy (
        anchor_id TEXT PRIMARY KEY REFERENCES pm65_consolidation_anchors(anchor_id),
        content_mode TEXT NOT NULL CHECK(content_mode IN ('derived_only','review_required')),
        candidate_keys_json TEXT NOT NULL, candidate_keys_sha256 TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_lineage (
        origin_key TEXT PRIMARY KEY REFERENCES pm65_consolidation_items(origin_key),
        anchor_id TEXT NOT NULL REFERENCES pm65_consolidation_anchors(anchor_id),
        origin_generation INTEGER NOT NULL, anchor_generation INTEGER NOT NULL,
        decision_revision INTEGER NOT NULL,
        CHECK(anchor_generation>origin_generation))""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_passes (
        pass_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, store_epoch TEXT NOT NULL,
        task_id TEXT NOT NULL, task_run_id TEXT NOT NULL, host_session_key TEXT NOT NULL, agent_id TEXT NOT NULL,
        context_generation INTEGER NOT NULL, initial_request_json TEXT NOT NULL, task_fence INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('open','done','deferred')),
        origins_json TEXT NOT NULL, origins_sha256 TEXT NOT NULL, begin_operation_id TEXT NOT NULL,
        next_batch_no INTEGER NOT NULL DEFAULT 1 CHECK(next_batch_no BETWEEN 1 AND 4),
        created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS pm65_one_consolidation_pass
        ON pm65_consolidation_passes(project_id,store_epoch,task_id) WHERE state='open'""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_retirements (
        pass_id TEXT PRIMARY KEY REFERENCES pm65_consolidation_passes(pass_id),
        operation_id TEXT NOT NULL, retiring_task_run_id TEXT NOT NULL,
        retiring_host_session_key TEXT NOT NULL, retiring_agent_id TEXT NOT NULL,
        descriptor_json TEXT NOT NULL, descriptor_sha256 TEXT NOT NULL,
        retired_ms INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS pm65_consolidation_batches (
        batch_id TEXT PRIMARY KEY, pass_id TEXT NOT NULL REFERENCES pm65_consolidation_passes(pass_id),
        operation_id TEXT NOT NULL UNIQUE, batch_no INTEGER NOT NULL CHECK(batch_no BETWEEN 1 AND 3),
        anchor_id TEXT NOT NULL REFERENCES checkpoints(checkpoint_id), payload_sha256 TEXT NOT NULL,
        context_generation INTEGER NOT NULL, active_request_json TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('planned','reserved','committed','stale','failed')),
        descriptor_json TEXT NOT NULL, descriptor_sha256 TEXT NOT NULL, plan_operation_id TEXT NOT NULL,
        receipt_id TEXT, proof_json TEXT, read_back_ms INTEGER,
        created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
        UNIQUE(pass_id,batch_no))""",
)


def ensure(conn):
    if not conn.in_transaction:
        raise ValueError('The continuity extension requires an explicit caller transaction.')
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'continuity_meta' not in tables or 'checkpoints' not in tables:
        raise ValueError('An existing continuity store is required.')
    row = conn.execute("SELECT value FROM continuity_meta WHERE key='schema_version'").fetchone()
    if row is None or str(row[0]) != '3':
        raise ValueError('The 6.5 extension requires continuity schema 3.')
    if 'pm65_meta' in tables:
        row = conn.execute("SELECT value FROM pm65_meta WHERE key='feature_version'").fetchone()
        if row is not None and str(row[0]) != str(FEATURE_VERSION):
            raise ValueError('Unknown feature schema; preserve it and refuse a downgrade.')
    for statement in DDL:
        conn.execute(statement)
    conn.execute("INSERT OR IGNORE INTO pm65_meta(key,value) VALUES('feature_version',?)",
                 (str(FEATURE_VERSION),))
    return FEATURE_VERSION
