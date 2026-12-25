> 6.2.1 workflow update: read API-6.2.1.md first for persistent task binding, native MCP form confirmation, and deferred unverified memory. Older host/certificate statements below describe the 6.2.0 baseline; see the delivered RELEASE-SCOPE.json and validation-evidence for the patch.

# Project Memory 6.2 API-2 current-request workflow

This is the interface for the Milestone 2 source candidate, not an installation or native-host qualification statement. The unchanged API-1 reference applies to schema 7. Schema 8 and continuity schema 3 require API 2 for request-bound work. INDEX remains format 2. The speed experiment is disabled.

Use `memory_db.py DATABASE OPERATION --request-json FILE` or the registered `memory_call(operation, request, project_root)` tool. Compact request tools accept the same strict JSON envelope. No adapter strips unknown request fields. Every invocation needs a fresh transport `request_id`; every mutation needs its stable effect `operation_id`. A lost reply is recovered using the same operation identity. Never save again under a new UUID to repair follow-up jobs.

1. Discover the exact project/epoch and registered worktree. Open the actual owner/task run with `task_open`, explicit `identity_binding`, canonical scope and the observed worktree hash. Host identity supplied by a caller is labelled unattested.
2. Before dependent memory operations, persist arrival with `request_notice`. Native command hooks record metadata synchronously when their event is delivered; they do not capture meaning. An explicit portable notice needs a persisted `EVT-UUID`. Unknown epochs and task bindings require their explicit notice controls. Identical text is not a duplicate identity. Neither timestamps nor UUID ordering establish message order.
3. Use `request_status` to obtain the exact pending set and revisions. `request_capture` atomically captures objective, dates, workflow, scope, outputs and conditions, or classifies explicit steering. Its transport request UUID is distinct from `active_request_ref.id`. Multiple unresolved inputs need explicit confirmed order. Uncaptured newer input blocks dependent memory operations; do not fall back to an older receipt or summary.
4. Recover the durable request with `resume_task`, reconcile saved artifacts and exact receipts, then prepare a current baseline with `prepare_context`. Read-only recovery does not authorize mutation. Current-input confirmation is an out-of-band adapter capability. An unsupported or unconfirmed host may inspect saved state but cannot claim that it knows the latest instruction.
5. For an effect managed by this memory workflow, reserve it through `request_plan_action` before performing it. Source reservations retain the future commit UUID. `commit_memory` must use that UUID, current request reference, mutation context, reserved action ID, expected observation revision, typed source mutations and exact output-to-record relationships. Source revisions, request/action progress, receipt and jobs are one durable transaction. Ordinary source writes never directly edit the controlled request record.
6. Observe progress with exact evidence. An unknown external effect stays unknown until independently observed; caller assertions do not prove it happened. Original operation keys and creating request provenance remain unchanged. Reuse of old artifacts is explicit and compatible; old receipts do not become proof for a new week.
7. Complete only through `request_complete` with the current context/request CAS and exact evidence. A recorded completion candidate with unfinished jobs remains `completion_pending`. Inspect the exact stored inventory and drain bounded follow-up jobs; never replace missing evidence with a successful-looking text reply.
8. Save provisional continuity using payload version 3 and its full `active_request_ref`. Checkpoints cannot change durable intent. Delayed old-request checkpoints, transfer/promotion and task lifecycle changes must pass the same current binding and ownership checks. After compaction/reset, resume and prepare a fresh baseline.

## Authorization boundary

The API manages Project Memory source records, request progress, receipts and
recovery. A memory context grants no permission to operate an external application;
a missing memory context does not revoke the user's clear current instruction.
`mutation_ready=false` blocks protected memory writes. `external_action_authorized=false`
means Project Memory has not supplied external authorization, not that the human
has withheld it. Browser, connector and ordinary file work use the current chat's
explicit scope, host policy and fresh evidence. Do not require terminal CONFIRM
solely to do that independently understood work.

When current instructions or prior effects are lost, ambiguous or conflicting,
stop the dependent action and clarify/reconcile. Do not use this distinction to
replay an unknown effect or infer sending, publishing or payment approval. Explicit
read-only requests still prohibit agent-initiated memory mutations. Independently
completed work is not a protected memory receipt or request completion; reconcile
through supported APIs later without invented reservations, confirmation or proof.

The stock command-hook/CLI installation records notice metadata, not trusted
latest-input attestation. `request_capture` records the agent's interpretation;
even `portable_user_confirmation` is caller-recorded provenance, not an input
attestor. Normal CLI calls therefore cannot prepare a mutation context unaided.
Do not run `resume_task --confirm-current-input` as a routine prelude to a separate
`prepare_context --confirm-current-input`: resume confirmation is invocation-scoped
and never authorizes the next invocation. If a protected memory baseline is actually
needed, `prepare_context` performs recovery and reconciliation itself. Completion
still performs its own fresh check. Never cache a successful confirmation as a
reusable boolean or set `current_input_confirmed` from model JSON.

## Portable confirmation and registered application capabilities

A directly operated terminal may use `--confirm-current-input REFERENCE` for `resume_task`, `prepare_context` or `request_complete`. Supply the request JSON in a file. The CLI displays the saved objective/dates/conditions and requires the user to type `CONFIRM REQ-...` on a real terminal. Confirmation is bound to the invocation and exact snapshot, rechecked at the final phase and kept inside the original deadline. A pipe or caller JSON cannot fake a human confirmation. This confirmation is not permission for external sending, publishing or other effects.

An embedding application may pass `adapter_capabilities` to the Python adapter, or call `register_adapter_capabilities(...)` before exposing the MCP server. The available application-owned registrations are `recovery_input_attestor`, `action_evidence_registry`, `recovery_evidence_attestors` and `request_acceptance_attestor`. Registration is not an MCP tool and is never read from model-supplied JSON. Each provider must follow the core's challenge, exact source-hash and fresh-evidence contract. There is no default provider that always returns confirmed. A transport SDK pass does not qualify native input coverage.

The native hook adapter accepts actual session/agent metadata and an explicit task hint when present. It uses a delivered `turn_id`/`message_id` for exact deduplication, or allocates a fresh UUID when none is present. It does not read transcript files, retain raw prompts, call models or infer message order. Delivered fixture tests only qualify this adapter code; real host/build/restart coverage remains separately unqualified. If neither the host nor a wrapper/agent ever observed and saved an instruction or notice, Project Memory cannot reconstruct it and may not know it existed.

## Typed hook and transfer controls

The API-2 `hook_event` route uses an explicit owned task and context generation. `UserPromptSubmit` synchronously saves only a portable metadata notice; public JSON never claims native delivery. Repeated explicit event identity deduplicates, and missing identity uses the operation UUID. Post-tool counters authenticate exact receipts, refuse reserved source UUIDs and do not capture meaning or authorize work. Lifecycle events delegate to an exact API-2 context reset within the original deadline. A shared monotonic `observed_host_generation` deduplicates matching compaction phases; without that observation a distinct delivered lifecycle event conservatively resets context again. Manual compaction retains the configured checkpoint requirement. Historical committed outcomes survive later observation failures.

`request_transfer` is a two-party, explicit offer and acceptance between compatible runs of the same logical task and exact worktree scope. An offer grants no receiving authority. Acceptance needs fresh input confirmation and preserves original capture/action/operation provenance. Subsequent receiving work retains both original-owner and receiving-owner pending-input barriers. Preparing a new mutation context after acceptance is mandatory; a transfer receipt itself does not authorize source writes or completion.

## Bounded source reads and restored notices

`prepare_context` returns its signed source-change `cursor`. `expand_records` requires the exact current request reference, context and versioned source refs; it registers a superset context carrying the same request/input binding and all prior dependencies. Current and historical request-intent bodies are denied through general source expansion. Use authenticated request status/recovery for intent. Explicit source versions and hashes remain exact; response overflow refuses instead of silently clipping source content.

`memory_changes` requires the same current request binding and a signed cursor. It returns complete source receipt groups and advances over out-of-scope and private request events without exposing their bodies. A stale knowledge ticket is labelled `rebaseline_required` and grants no mutation permission. Explicit `baseline_if_needed=true` invokes full current-input confirmation and context preparation inside the same deadline. A read response never completes a request or authorizes an external effect.

After an explicitly authorized paired restore, a previously noticed old-epoch message remains a barrier. To reconcile it, call `notice_resolve_epoch` with `reason=operator_reconciled_restored_epoch`, the exact old event/envelope hash, current restored `task_run_id`, completed `restore_receipt_id`, `confirmed=true` and one stable operation UUID. The original envelope and epoch remain unchanged. The result identifies a new `recapture_event_id` that stays pending until new structured intent is captured with explicit ordering. `no_request_change` cannot substitute for that recapture. This special route requires authenticated completed restore proof; ordinary unknown-epoch resolution does not accept restore-only fields.

## Compatibility and outcome preservation

Raw legacy writes against schema 8 return `LEGACY_INTENT_UNBOUND` with no effect. Use the typed API-2 operation; the adapter never silently drops request fields. Explicit legacy inspection aliases remain read-only. The existing checkpoint shell/PowerShell front doors accept payload 3 and require `PROJECT_MEMORY_TASK_RUN_ID`, `PROJECT_MEMORY_CONTEXT_GENERATION`, `PROJECT_MEMORY_OPERATION_ID`, and actual `--host` / `--host-session-id`; the payload carries the current request reference.

CLI and MCP preserve exact authenticated receipt/result, known commitment, unknown outcomes and retry semantics even when optional response serialization fails. A serialization failure is a failed response, not a fresh-source retry instruction. Native Windows directory durability, real GUI lifecycle and native/SDK transport qualification must be reported independently from deterministic source-layout tests.


## Retention and historical proof

API-2 cleanup retains contexts, jobs and events that are still needed to authenticate immutable receipt or active request evidence. An expired or revoked context may remain as historical proof; retention never restores its mutation authority. Change-history pruning advances only through a contiguous safe prefix and stops at a protected receipt, so a cursor cannot silently skip protected request/source history. New work still needs an unexpired current context, exact request/input binding and normal source dependencies.

## Explicit read-only requests

An explicit read-only instruction prohibits agent-initiated memory writes, including
input classification. Do not call request_capture (even no_request_change),
notice_bind, notice_resolve_epoch, request_select, task_open, prepare_context,
context_reset, checkpoint, commit_memory, jobs_run, maintenance or a projection
refresh merely to answer an inspection or saved-knowledge question. Never clear,
archive or bind a pending notice to make a read succeed.

The native UserPromptSubmit hook may already have recorded arrival metadata before
the agent begins. Leave that notice pending. Its capture message requires resolution
before dependent Project Memory saves; it does not require classification
before an explicitly read-only inspection. Report pre-existing automatic hook writes
separately from the agent's read operations. Do not claim the entire turn was
write-free when the host recorded a notice.

Use the installed API-2 discover/status and notice_status for unbound inspection.
Use request_status only with an already known binding belonging to this exact
chat. If no such binding exists, report that fact instead of opening a task. A
REQUEST_CAPTURE_PENDING response may contain valid stored inspection data; report
it as pending, without treating it as permission to continue mutable work.

For a saved-knowledge question, read existing published Markdown and referenced
source files as historical evidence, cite record IDs and dates, and flag uncertain
projection freshness. If the current supported guarded source-read operation is
blocked or needs context registration, report the limitation. Do not use legacy
search, API-1 preparation, raw SQLite queries or imports to bypass request, scope,
owner or storage checks. Read-only source inspection does not prove a current
request complete or make a saved progress report a live operational check.

Resume normal input capture, request recovery and context preparation only when
the user authorizes dependent work. Keep pending notices and their original
identities so the existing safety checks still apply.
