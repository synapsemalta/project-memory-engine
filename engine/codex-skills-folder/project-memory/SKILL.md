---
name: project-memory
description: Project Memory 8.3.1 persistent project memory with exact task binding, bounded recovery and guarded native checkpoints.
---

# Project Memory 8.3.1 release candidate

Read references/API-8.3.1.md first for the current workflow. Use RELEASE-SCOPE.json
and native discovery for version evidence. Older versioned references are historical.
S9 validation is in progress; installation does not qualify automatic saving or
native hosts. Automatic defaults are enabled, subject to host capability, exact
identity and current-input guards. Handoff stays disabled.

Use MEMORY_DIRECT_IO=1 for every local caller. Preserve both stores, history,
vectors, identities, settings and paired backups. Read-only requests use supported
discovery/search/status without task creation, input capture or checkpoints.
For authorized changes, follow API-8.3.1 request capture, context preparation,
native checkpoint, guarded consolidation and receipt verification. Recovered
checkpoints are provisional. Never fabricate user confirmation or hook trust.

A copy-ready search (the request of `memory_search_saved`; values in angle
brackets come from discover and the capture notice):
`{"api_version": 2, "request_id": "<new uuid>", "project_id": "<project_id>",
"store_epoch": "<store_epoch>", "host_session_key": "<host_session_key>",
"agent_id": "root", "worktree_id": "WT-main", "expected_worktree_sha256":
"<observation_sha256 of WT-main in discover's registered_worktrees>",
"query": "<your question>", "also": ["<the same in other words>", "<and in others again>"], "max_records": 8}` (optional `intent`: auto, exact,
conceptual, history or implementation). Always send `also`: one wording with the words
the note itself might use, one more general. A search takes no task_run_id or
context_generation.
