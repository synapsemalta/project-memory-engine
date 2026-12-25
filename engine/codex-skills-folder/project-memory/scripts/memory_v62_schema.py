# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Fresh Attempt 01 / M1: additive request-storage foundation, not business APIs."""
DURABLE_SQL = '''
CREATE TABLE IF NOT EXISTS pm_input_events (
 event_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, store_epoch TEXT NOT NULL,
 host TEXT NOT NULL, host_session_key TEXT NOT NULL, agent_id TEXT NOT NULL,
 ingress_owner_key TEXT NOT NULL, task_run_id TEXT, worktree_id TEXT,
 native_event_id TEXT, identity_namespace TEXT NOT NULL, host_order_token TEXT,
 predecessor_event_id TEXT, arrival_seq INTEGER NOT NULL UNIQUE,
 state TEXT NOT NULL CHECK(state IN ('pending','captured','classified','ambiguous')),
 event_sha256 TEXT NOT NULL, metadata_json TEXT NOT NULL, envelope_sha256 TEXT NOT NULL,
 content_available INTEGER NOT NULL CHECK(content_available IN(0,1)), redacted INTEGER NOT NULL CHECK(redacted IN(0,1)),
 observed_at_ms INTEGER NOT NULL, resolution_operation TEXT, resolution_receipt TEXT,
 resolved_request_refs_json TEXT NOT NULL DEFAULT '[]', affected_runs_json TEXT NOT NULL DEFAULT '[]',
 epoch_resolution_json TEXT, binding_observation_json TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS pm_input_native_identity
 ON pm_input_events(ingress_owner_key,identity_namespace,native_event_id) WHERE native_event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS pm_input_owner_pending ON pm_input_events(ingress_owner_key,state,arrival_seq);
CREATE INDEX IF NOT EXISTS pm_input_run_pending ON pm_input_events(task_run_id,state);
CREATE TABLE IF NOT EXISTS pm_request_bindings (
 task_run_id TEXT NOT NULL, active_request_id TEXT NOT NULL, request_record_id TEXT NOT NULL,
 ingress_owner_key TEXT NOT NULL, task_id TEXT NOT NULL, worktree_id TEXT,
 binding_state TEXT NOT NULL CHECK(binding_state IN('active','paused','terminal','history')),
 selected INTEGER NOT NULL CHECK(selected IN(0,1)), binding_revision INTEGER NOT NULL,
 capture_input_revision INTEGER NOT NULL, originating_run TEXT NOT NULL,
 completion_receipt_id TEXT, completion_record_version INTEGER,
 PRIMARY KEY(task_run_id,active_request_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS pm_request_selected ON pm_request_bindings(task_run_id) WHERE selected=1;
CREATE INDEX IF NOT EXISTS pm_request_lifecycle ON pm_request_bindings(active_request_id,binding_state);
CREATE TABLE IF NOT EXISTS pm_request_actions (
 active_request_id TEXT NOT NULL, action_id TEXT NOT NULL, intent_revision INTEGER NOT NULL,
 output_refs_json TEXT NOT NULL, condition_refs_json TEXT NOT NULL, action_type TEXT NOT NULL,
 request_sha256 TEXT NOT NULL, operation_id TEXT, external_key TEXT,
 project_id TEXT NOT NULL, store_epoch TEXT NOT NULL, task_run_id TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('planned','committed','unknown','verified','failed','cancelled')),
 observation_revision INTEGER NOT NULL, evidence_json TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
 last_observation_operation TEXT, PRIMARY KEY(active_request_id,action_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS pm_request_action_operation ON pm_request_actions(store_epoch,operation_id) WHERE operation_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS pm_request_action_external ON pm_request_actions(store_epoch,external_key) WHERE external_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS pm_request_action_state ON pm_request_actions(active_request_id,state);
'''
DURABLE_COLUMNS = {
 'pm_task_runs': {'input_revision':'INTEGER NOT NULL DEFAULT 0', 'request_recovered_generation':'INTEGER',
                  'request_recovery_hash':'TEXT', 'request_mode':"TEXT NOT NULL DEFAULT 'legacy_unbound'"},
 'pm_contexts': {'active_request_id':'TEXT','intent_revision':'INTEGER','request_record_version_at_prepare':'INTEGER',
                 'input_revision':'INTEGER','input_set_hash':'TEXT','request_binding_revision':'INTEGER'},
}
CONTINUITY_COLUMNS = {
 'pm_checkpoint_meta': {'active_request_id':'TEXT','intent_revision':'INTEGER','request_record_version':'INTEGER',
                       'input_revision':'INTEGER','request_binding_revision':'INTEGER'},
 'pm_task_state': {'active_request_id':'TEXT','request_intent_revision':'INTEGER','request_record_version':'INTEGER',
                   'request_input_revision':'INTEGER','request_binding_revision':'INTEGER','request_reconciled_generation':'INTEGER'},
}
