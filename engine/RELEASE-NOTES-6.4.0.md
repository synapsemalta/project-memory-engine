# Project Memory 6.4.0

Installer and engine both report 6.4.0. API 2, durable schema 8, continuity schema 3
and INDEX 2 remain unchanged. Preserve both stores, history, embeddings, backups,
project/epoch identities, explicit INDEX policy and handoff settings. Use
MEMORY_DIRECT_IO=1 for all local WAL callers. Do not auto-upgrade a live project.

## Ordinary recall and semantic verification

Use `memory_search_saved` (the API-2 operation `search_memory`) for ordinary saved
knowledge questions and semantic-search verification. This operation is read-only.
It does not open a confirmation form, create or bind a task, capture/classify input,
acknowledge notices, prepare a mutation context, write memory, run jobs, or refresh
projections. Pending notices remain pending. Do not use `prepare_context` merely
to search memory or verify semantic retrieval.

First use `discover` to obtain the exact project/epoch and registered worktree.
Select the worktree belonging to the actual selected project, never a global latest
task. Supply `api_version: 2`, a fresh `request_id`, `project_id`, `store_epoch`,
the actual `host_session_key` and `agent_id`, `worktree_id`, its discovered
`expected_worktree_sha256`, and `query`. Optional fields are `intent` (`auto`,
`exact`, `conceptual`, `history`, `implementation`), `exact_refs`, `max_records`
(0–50), `budget.max_bytes` (2048–65536, default 16000) and `deadline_ms`.

The response contains saved `required` and ranked `relevant` knowledge, source
identifiers/revisions, the observed scope and snapshot, plus actual retrieval
status. `retrieval.semantic_status=available` means the provider participated;
inspect returned records as well. Disabled/unavailable/incompatible-vector status
must be reported accurately. Read-only results have no context ticket and grant no
authority to write memory, treat historical intent as current, or take external
actions. Request records and provisional continuity are not general search results.

Project/epoch, worktree fingerprint, filesystem allowlist, migration/restore state,
scope, source integrity and response-budget guards remain enforced. No legacy
API-1 fallback or raw database bypass is needed or permitted.

## Protected memory changes

The existing exact task/request binding, current-input, evidence, receipt and
mutation-context requirements in API-6.2.1.md and API-6.3.1.md remain in force for
protected memory changes and recovery of uncertain intent. A successful search
never substitutes for those checks. Never answer a human form for the user or
turn missing input coverage into `current_input_confirmed=true`.

When a native confirmation form is genuinely needed, the initial form permits
five minutes for the human response. Only the measured, invocation-bound form
wait is excluded from the processing deadline; processing, retrieval and storage
retain their original bounded allowance. The generated host tool timeout is 360
seconds. Cancel, decline, expiry, late response, changed input, scope or context
still refuse authority. No approval is cached across calls, restarts or chats.

Codex's Ask for approval mode was used to diagnose form delivery; it is not a
requirement for ordinary search. Approve for me can handle eligible tool approvals
while a genuinely human current-input form remains separate. Do not change a user's
permission mode automatically. Do not make users repeat prompts to compensate for
a missing capability; report the specific unavailable protected operation.

## Validation scope

Use disposable stores for automated tests. Distinguish source/unit tests, native
Codex protocol tests, actual desktop UI observations, and Windows hosted checks.
No successful search certifies durable promotion or recovery after real compaction.
Handoff remains disabled and full native lifecycle qualification remains false.

## Setup cold-start correction

Setup loads the selected embedding model in a separate cancellable stage (up to
five minutes), then runs the same vector and semantic similarity test with its
original 90-second limit. Loading alone never marks search verified. Existing
Ollama installations and downloaded models are reused. No memory schema changed.

## Hook delivery identity fixed in 6.3.6

Codex tool hooks use the actual tool_use_id (or tool_call_id), retaining exact
delivery retries. A turn_id groups many events and is no longer used as their
deduplication key. Events without a delivery identifier are treated as separate
observations. This repairs checkpoint gap tracking and repeated lifecycle resets;
it grants no memory context, input confirmation or external-action approval.

## Older-format activation in 6.3.7

Setup recognizes the stored database layout, independently of the advertised old
release name. Recognized unversioned and schema 1-5 layouts are backed up and
trialled before the additive bridge to schema 6, then the existing 7/2 and 8/3
migrations run. Historical 2.0 and 3.0 definitions, the schema-4 layout retained in
5.5, and 6.0/6.0.1 definitions provide the synthetic fixtures. No claim is made
that every historical release or custom database has been tested. Unknown layouts,
future schemas, mismatched pairs and genuinely interrupted upgrades still stop
before migration. Existing memory, vectors, custom columns, settings and INDEX
content are preserved; migration adds the current engine structures and identity.

Historical path-inventory files are recognized by their filename purpose and JSON
structure, without a release-number whitelist. They are preserved. An arbitrary
file with no state is not silently treated as a completed upgrade.

The activation prompt explicitly authorizes fresh setup or a supported upgrade in
the selected project. Projects already matching the exact payload are a no-op.
Existing 6.3.6 native lifecycle evidence covers the unchanged hook/confirmation/
checkpoint/promotion/search implementation, not a new native desktop run of 6.4.0.

## Configuration preservation retained from 6.3.8

Legacy migration preserves the original configuration bytes, including Windows CRLF line endings, while appending missing runtime defaults in the existing newline style. Setup uses a distinct 6.4.0 release directory so completed 6.3.7 installations can upgrade without replacing an immutable package in place. Both engine and installer report 6.4.0. Live projects require their normal explicit activation/upgrade and paired backups.

## Desktop project setup in 6.4.0

The setup wizard discovers local project locations from known installer and host metadata, shows the installed version, and upgrades only projects explicitly selected by the user. Project files and database format determine compatibility. Standard setup does not start model turns. Required host trust and native execution remain separately verified.
