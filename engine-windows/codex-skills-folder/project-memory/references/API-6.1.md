# Project Memory 6.1 interface

The canonical entry point is `python memory_db.py PROJECT/project_memory/memory.sqlite OPERATION --request-json request.json`. `--request-json -` reads one JSON object from stdin. Add `--direct-io` or `--no-direct-io` only to make an explicit profile choice. Otherwise the stored profile applies; new local projects default to local-direct. An offline-copy project must not be live-opened in WAL mode.

One request produces one JSON envelope. Every request needs `api_version: 1` and a fresh `request_id` UUID. Mutations need a stable `operation_id` UUID. Replays can change request_id but must preserve semantic request content and operation_id. Strict parsing rejects duplicate keys, nonfinite numbers and unknown fields.

Discovery request:

```json
{"api_version":1,"request_id":"11111111-1111-4111-8111-111111111111"}
```

Migration request, only after authorized quiescence:

```json
{"api_version":1,"request_id":"11111111-1111-4111-8111-111111111111","operation_id":"22222222-2222-4222-8222-222222222222","host_session_key":"host:actual-chat-id","agent_id":"root","confirmed":true,"quiesced":true,"deadline_ms":30000}
```

Use unique UUIDs for real operations; example UUIDs are placeholders. `dry_run:true` is a read-only migration preview. Migration creates verified paired preimages and a private restart journal. An interrupted migration blocks ordinary writes until its identical request completes. Historical source/vector/checkpoint bytes remain intact; migration performs no network embedding backfill.

After migration, add its `project_id` and `store_epoch` to the common request. `task_open` adds operation_id, actual host_session_key, agent_id, task_id, worktree_id (`WT-main` for the registered main root), and objective. Optional `scope` identifies actual task/branch/path/topic boundaries; narrowing scope to hide relevant policy is invalid. `register_worktree` explicitly registers an allowed canonical path and branch observation before a branch task is opened.

Add the returned task_run_id and context_generation to task requests. `prepare_context` accepts query, intent (`auto`, `exact`, `conceptual`, `history`, `implementation`), exact_refs, max_records and budget. Example budget: `{"max_bytes":16000}`. A complete response contains data.context_id (also mutation_context_id), required knowledge, optional evidence, exact dependencies and a cursor. Required overflow returns CONTEXT_INCOMPLETE and no ticket. Exact-token requests without a supported tokenizer return TOKENIZER_UNAVAILABLE.

`expand_records` takes context_id and refs with kind/id/version. It returns an immutable superset ticket. `memory_changes` takes context_id and cursor. Cursors are bound to project, epoch, task, generation, scope, policy and a fixed high-water mark. An expired or incompatible cursor requires a new baseline.

`commit_memory` takes operation_id, context_id and mutations. Example mutation:

```json
{"action":"create","kind":"task","id":"TASK-example","expected_version":0,"content":{"summary":"A concrete next task"}}
```

Kinds: decision, constraint, task, step, artifact, implementation, verification, wording. Update/delete requires the exact existing version; delete also requires an explicit reason. All mutations, version history, source mirrors, FTS, receipt, events and jobs commit atomically. Accepted/operative decisions, constraints and approved wording cannot be changed or retired without approval. Verification evidence has exact subject_refs, method, result, environment and evidence provenance; an implementation claim is not verification.

Approval is supplied by a trusted embedding adapter callback. The generic MCP server does not invent an approval actor from caller JSON. For a directly operated terminal, `--confirm-approval REFERENCE` displays the request and requires the human to type `APPROVE OPERATION_UUID` on a TTY. An application integrating the core can provide approval_attestor only after its own authorized human interaction. Do not use a shell pipe as a fabricated approval.

Optional commit fields: dependencies, task_fence, wait_for (`saved` or `follow_up`), and continuity_update. The latter accepts exactly one of `{"checkpoint": PAYLOAD_V2}` or `{"checkpoint_id":"CP-..."}`. Delivery creates or links provisional task continuity after the source commit; it cannot approve source. References must belong to the task and generation. Failed delivery is visible and retryable.

`checkpoint_task` takes operation_id, payload and optional trigger. Payload v2 includes payload_version=2, project_id, task_run_id, context_generation, scope, objective, current_subtask, exact_next_action, last_completed, and the lists working_files, evidence, user_constraints, provisional_hypotheses, open_questions, active_task_ids and relevant_decision_ids. Optional source_refs have exact kind/id/version. Payload limit is 64 KiB after redaction and workspace observations. `resume_task` returns provisional data and workspace reconciliation, never durable authority.

`context_reset` takes operation_id, reason and previous_context_generation; optional observed_host_generation deduplicates native events. It revokes old mutation contexts before continuity delivery. `task_claim`, task_renew and task_release use monotonically increasing fencing; lease expiry or clock uncertainty cannot make an old fence current. Consult the bundled specification for operation-specific limits and required fields.

`jobs_status` reports queued/running/retry_wait/blocked/failed work. `jobs_run` accepts max_jobs (1–1000) and optional worker_id. CLI aliases `jobs_run --once --max-jobs 20` execute one bounded invocation. Jobs recheck source version, input hash, provider identity, claim generation and expiry before publication. Provider calls happen outside database guards. No resident worker is installed.

`jobs_retry` needs confirmed=true and job_ids. `request_backfill` additionally needs provider_permission=true. `import_ferry` needs confirmed=true and an allowed path; legacy unversioned files require legacy_policy=hints. `maintenance` requires confirmed=true and a supported action: cleanup, reindex_fts, index_policy, index_snapshot, refresh_index or resolve_clock. INDEX policy/snapshot changes require expected_revision. Cleanup preserves history, receipts, inbox dedupe, active recovery and referenced checkpoints.

`restore_project` requires confirmed=true, accept_data_loss=true, durable_backup, continuity_backup and reason. It preserves current preimages, rotates the epoch and revokes old contexts/fences. It cannot promise lossless recovery of writes newer than the selected backups. Restore before known durable acknowledgment can return unknown/recovery-required. After a durable receipt exists, incomplete continuity returns restore_incomplete with the known receipt. Normal writes remain blocked until the identical restore request finishes.

All mutation envelopes report commit_state, receipt_id, durable_committed, continuity_committed, retry_safe, same_request_retry_safe, follow_up, warnings and metrics. Preserve them through transport errors. Never turn a committed source result into an invitation to repeat a fresh write because INDEX, provider work, continuity delivery or UI serialization failed.

## REVIEW-R2 corrections

A changed registered worktree observation requires explicit compatible task rebinding before a fresh context can be issued. Same-generation continuity delivery uses causal source order; delayed delivery cannot replace newer intent. Every promoted item inherits the checkpoint source_refs as current-revision dependencies. See the outer REVIEW-R2-CONTRACTS.md for these narrow contracts.

Late paired-restore failure after the durable receipt exists returns ok=false/status=restore_incomplete while preserving durable_committed, receipt_id and retry_safe=false. Resume only the identical restore request. Worker control commits and refused legacy CLI process exits preserve the typed outcome. Distinct valid vector jobs keep the first validated exact-identity vector; current vectors and verified current INDEX output may satisfy later derived jobs without repeated provider/render work.


## REVIEW-R3 worker and restore outcomes

`jobs_run` and `jobs_status` accept optional `receipt_id` and `job_ids`; combined filters intersect. `job_ids` contains 1–100 unique UUIDs. Drain the source receipt when completing one caller workflow. `jobs_status` with `include_completed: true` includes bounded terminal/pending rows, target and claim diagnostics. Check `has_more` before treating the returned inventory as complete. Default unfiltered administrative draining and the concise pending status view remain supported.

A worker reserves part of its original deadline for fenced cleanup and stops new claims when that budget is insufficient. On an error, its response retains processed jobs, known commits, and any unresolved claim with expiry. `same_request_retry_safe` is null for `jobs_run`: inspect scoped job state before continuing work. Do not repeat the source mutation with a fresh operation ID. Empty and slot-blocked polls do not publish an unchanged offline database.

Restore records plane outcomes separately from final journal publication. Known continuity commitment remains true after an observer error; unknown publication remains null. `paired_restore_complete` is true only after the completion journal is successfully published. A stage-5 journal failure returns `restore_incomplete` even if both database effects committed. Resume the identical restore operation to finish the journal without repeating its generation change. See REVIEW-R3-CONTRACTS.md for the full bounded contract.

Windows NTFS candidate: legacy API-1 `migrate_project` uses a 30000 ms default
when the caller omits `deadline_ms`. Explicit budgets retain their original hard
deadline and 30000 ms maximum. Ordinary calls and non-Windows defaults stay at
5000 ms. The migration example above already supplies the administrative budget.
