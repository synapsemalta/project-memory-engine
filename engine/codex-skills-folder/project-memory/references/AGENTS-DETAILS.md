# Project Memory 6.6.0: protocol details (read on demand)

This file holds the detailed protocol notes that used to sit in every AGENTS.md
block. AGENTS.md keeps the rules needed on every turn and points here by heading.
Version notes marked 6.5.x describe when a behaviour arrived; they still apply.

Adapter updates and rollbacks use the offline code-only front door described in
`references/ADAPTER-REPAIR-8.3.1.md`. Each activation receives a new fingerprint
generation and requires capability re-verification. This does not upgrade a live
project automatically or supply host trust.

This candidate is undergoing S9 validation. Implementation through S8 has been
reviewed; the complete platform and native-host matrix remains unfinished.
Live installation requires the user's explicit authorization and the documented
backup and preservation procedure. Read project_memory/references/API-8.3.1.md first;
this section supersedes historical release prose in this package.

API 2, durable schema 8, continuity schema 3 and INDEX 2 are retained. The upgrade
adds feature-version-1 working-store tables. Existing rows, vectors, identity,
epoch, history and settings must survive unchanged. Handoff remains disabled;
qualified_profiles remains empty. Use MEMORY_DIRECT_IO=1 for all local callers.
Shared file systems are refused before SQLite access.

Discovery and status return only bounded public store metadata: identity, schema,
storage and migration fields. Internal event history and signing material stay
inside the stores. An oversized required public value causes an explicit
`CONTEXT_INCOMPLETE` response; discovery never rewrites or truncates stored data.
Native `memory_discover` accepts `request: {"api_version": 2}` and generates an
omitted transport `request_id`; since 6.5.5 `memory_health_status` does the same.
An explicitly supplied ID must still be a UUID.
Direct API/CLI callers supply their own UUID. This convenience supplies neither
an effect operation ID nor native input confirmation or task identity.

## Candidate lifecycle

The same working host AI chooses checkpoint content and decides consolidation.
Code observes usage, schedules bounded requests, verifies saved receipts and
retrieves bounded recovery material. No separate model API is introduced.

Use the supplied operation schemas and exact current project, epoch, native chat,
task, request and generation. Read-only health/status reports distinguish a
connected MCP server from observed hooks, delivery, verified saves and recovery.
An unfamiliar host version requires capability re-verification. A fixture pass,
installed adapter manifest or successful connection does not qualify a host.

Cowork's assisted fallback can expose explicit saved-checkpoint retrieval through
`memory_resume_task`. Its capability is `assisted_checkpoint_retrieval`: bounded,
complete provisional details, with no mutation or completed-recovery authority.
The expected inspection result may be `REQUEST_RECOVERY_INCOMPLETE` while the
checkpoint details themselves are complete. This is distinct from
`memory_recovery_package`, which requires an acknowledged episode and its shared
recovery ledger. Health and delivery evidence retain that distinction. Neither
path is verified merely because the server connects; no automatic schedule,
injected card or unattended consolidation follows from assisted retrieval.

The scheduler uses capacity-based intervals (default divisor 5),
bounded retries and a verified fallback. Same-model unexplained capacity jumps
must not enlarge its interval or recovery budget. The 6.5 package enables the
scheduler, recovery, consolidation and Claude adapter support by default in code.
Existing explicit project opt-outs remain effective; config.yaml is not rewritten.
The M1 test spike stays off. These defaults grant no native capability, input
confirmation or hook trust. Installing the package alone is not proof of reliable
automatic checkpointing; verify the actual host's reported state and receipts.

For an authorized task that changes project files or memory, the same working AI
captures the request, reconciles it and prepares its baseline, then saves an
initial compact working checkpoint through the native `memory_checkpoint_task`
tool. Include the objective, constraints, evidence and exact next action; continue
saving meaningful milestones and corrections. This is ordinary task continuity,
not a startup test. Do not create a checkpoint for an explicitly read-only request
or override an explicit checkpointing opt-out. A CLI checkpoint remains useful
provisional memory but cannot prove the native MCP channel.

The initial checkpoint's native receipt and observed command hooks allow code to
establish the tool-count fallback. At save time, code records the actual hook
runtime already observed for this exact task and the native MCP runtime. They
may use different Python interpreters. Both interpreter identities and full
fingerprint digests are retained, and every other dependency must agree. This
evidence does not come from model-supplied JSON.

A checkpoint saved after the hook runtime was observed but before enough command
events have run is re-read once when the count is sufficient. That re-read does
not reset the saved-progress baseline, elapsed time or tool count. A save made
before any command runtime was observed cannot establish this pairing later.
If either runtime changes, a fresh native save/read-back must establish the new
pair; old evidence remains historical. A missing native receipt or mismatched
host, adapter or integration dependency stays unverified.

Read-only health aligns hook evidence with the exact observed MCP runtime through
that receipt-bound pair. A different interpreter alone is not reported as a host
update when both roles have been verified together. Lost hooks, later meter or
read-back failures, changed dependencies and incomplete pairings still degrade
the affected capabilities. Health checks do not write a capability pass or grant
source authority, and this in-use observation does not qualify the native suite.

Hooks and task leases (6.5.2): a chat's own hook observations and the
compaction or restart reset they reserve never need the agent's task fence.
They only lower authority (count events, force a fresh context), so a held or
released lease no longer refuses them. Protected writes and agent-called
context_reset keep their fence check.
Health counts Setup's global Codex dispatcher in `~/.codex/hooks.json` as
configured hook entries (`integration.hook_sources` shows project and global).

Finishing recovery and completing a request in a native chat (6.5.3):
- The recovery card names everything the first call needs: `memory_prepare_context`
  with the card's `active_request_ref`, task and generation, a short `query`,
  `input_mode: current_request`, `response_format: compact`, `max_records: 0`.
  Call it before any other memory read; package reads share the same recovery
  allowance, and since 6.6.0 health and status reads are capped at 4 KB
  (`continuity.status_read_max_bytes_during_recovery`) until recovery finishes.
  A recovery with no recovery read for 2 hours stops pausing checkpoint requests
  (`continuity.stalled_recovery_timeout_minutes`); it is not recovered, so writes
  still need a fresh complete preparation.
- Capture pending input first. Capture changes `binding_revision` (and
  `input_revision`); take both from the capture's `persisted_operation_result`.
- When the task has a lease, the card shows it. A released or expired lease must
  be claimed (`memory_task_lease`, `action: claim`, the shown `expected_fence` and
  `expected_owner_task_run_id`) before capture or saves; claiming needs
  `context_generation` like every task call (`memory_request_status` takes it
  optionally since 6.5.5).
- `request_complete` (and a `resume_task` that verifies a pending completion) use
  the chat's own current-turn capture, like preparation. The Codex server gives
  each such call its own single-use observer; no form or human confirmation is
  claimed. A plain `resume_task` read never starts depending on it.
- Refusals during recovery name a missing or malformed field (`details.field`)
  instead of a generic "did not provide a complete recovery response".

After compaction, finishing the request (6.5.4):
- The first prompt after compaction gets its own short, accounted
  "PROJECT MEMORY CAPTURE REQUIRED" notice next to the card. The hook's internal
  notice inspection is no longer billed to the recovery allowance (it used to
  crowd that notice out of the small no-meter allowance right after compaction).
- When a refusal names its next step (capture pending input, recovery_end), do
  that step; never repeat reads automatically.
- Order: memory_request_status (pending IDs, hash, revisions) -> claim the lease if
  the card says so -> memory_request_capture -> memory_prepare_context ->
  memory_request_plan_action (reserve the output's source operation) ->
  memory_commit with `output_records` and `wait_for: follow_up` (runs the save's
  follow-up jobs, including embeddings, before replying) -> memory_request_complete
  (`consolidation: done` after one bounded pass; `deferred` only when a pass is not
  possible now; since 6.6.0 notes unsorted for 7 days are parked) -> `jobs_run` for the
  completion receipt (memory_call, with its own new operation_id) ->
  memory_resume_task, which reports
  `completion_state: completed`. Use the newest request reference each time:
  capture returns new `binding_revision`/`input_revision`; plan and commit return
  `persisted_operation_result.active_request_ref`.
- memory_resume_task now defaults to the full 64 KB bound; its result is never
  paged, and even a small task exceeded the old 16 KB default.
- memory_discover's `native_session_observation.main_agent_id` is `root`.

Rough edges from the first full cycle and the first real-project session (6.5.5):
- `memory_request_status` accepts `context_generation`; when it is not the task's
  current generation it refuses with REBASE_REQUIRED and says to read it again.
- The "capture required" notice names the task, task_run_id and generation this
  chat's hooks are bound to (often an automatically opened task), so capture
  there, or move the notice to your own task with notice_bind.
- Host tool-call IDs that happen to contain a long digit run (Codex call IDs are
  random hex; about 1 in 20) no longer trip the card-number screen and refuse the
  hook. Such an ID is kept as a stable derived UUID for exact replay.
- Recovery preparation acknowledges its continuity baseline in the same call
  (it used to warn CONTINUITY_UNAVAILABLE on every recovery preparation).
- A missing operation_id or request_id says "Missing"; task_open explains the
  identity_binding object and context_generation 0.
- A checkpoint refused for its request reference names the reference
  (`active_request_ref` or `payload.active_request_ref`) and its five fields: id,
  intent_revision, record_version, binding_revision, input_revision. Copy them
  from the latest capture, prepare or plan result.
- `memory_health_status` fills in an omitted transport request_id, like discover;
  it needs project_id, store_epoch, host_session_key and agent_id (as discover
  returns them).
- During an open recovery, `request_status`'s content-free pending-input reply
  (`data.pending_input`) now says to capture it (`retry_action:
  capture_pending_input_then_prepare_context`) instead of the generic "inspect or
  stop" text, which an agent told to stop on refusals could read as "stop".
- The Cowork connector fills in the transport request_id for discover, status and
  health, and its transport refusals say why.

Health during batched calls (6.5.6): Codex runs a PostToolUse hook after every
tool call, memory calls included, but that hook lands just after the call returns
and Codex often sends several calls at once. The server's hook-silence check
(`health_hook_silence_calls`, default 2) now counts a completed call only after a
10-second settle window passes with no new hook (`settled_calls_since_hook` and
`hook_settle_seconds` in `server_health`). Batched calls no longer add an
"automatic checkpointing unavailable: hooks_not_observed" warning while hooks
run; hooks that never arrive are still reported once the window passes.

Clearer refusals (6.5.7, from LIVE-TEST-7): every malformed request ID gets one
message naming the format (`REQ-` followed by a lowercase UUID; copy the current
one, make a new one only for a new request). A scope whose `project_id` is wrong
names `scope.project_id` and the full scope fields; a checkpoint whose scope is
not its task's returns the exact task scope in `error.details.expected_scope`.
A checkpoint's request reference, task run/generation and scope mismatches are
reported separately, and a checkpoint for a request that is no longer active says
which state it is in (for example "completion pending"). A call that runs inside
a task but arrives without `task_run_id` (jobs_run, for example) says to add
`task_run_id` and `context_generation`; a save without its `active_request_ref`
says so; `task_open` names the scope shape it needs. Read refusals keep these
fixed texts (with their own `retry_action`) instead of the generic bounded
diagnostic; any other refusal text on a read stays omitted as before.

Fewer refusals (6.5.8, from LIVE-TEST-8): `resume_task` and `consolidation_status`
find the task's selected request themselves. An `active_request_ref` sent to them
that names that selected request (any revision) is now set aside instead of
refused; a reference to any other request is still refused with "does not accept
active_request_ref". In Cowork, whose connector has no hooks, the "automatic
checkpointing unavailable" warning now says so and appears once per project
(again after 30 minutes or a change), not on every call.

Recovery shares one allowance across the hook card and subsequent reads. Do not
retrieve every page or treat the 1 MiB response ceiling as remaining model context.
The recovery card supplies the freshly inspected selected request reference.
For unchanged input in the same captured native turn, call one compact
`memory_prepare_context` with that exact reference, task/generation,
`input_mode: current_request` and `max_records: 0`. Its complete baseline includes
usable provisional checkpoint content. A package read is not a prerequisite;
package-first delivery can consume the room needed for preparation. Pending input
still requires capture. On refusal, stop automatic reads rather than retrying or
fetching a package. `memory_recovery_package` remains available for deliberately
chosen provisional inspection and grants no recovery or write authority.
Checkpoints recovered from older generations are provisional support. Reconcile
the current instruction and exact receipts before promoting an item. Consolidate
before request completion, track every selected item's disposition and inspect an
existing batch's operation receipt before attempting any retry. Never replay an
already committed source effect to repair follow-up bookkeeping.

During an open recovery with pending input, `request_status` returns
`response_format: request-control-v1`: the complete pending event IDs/hash,
task/generation, input/binding revisions, and request references and lifecycles.
It explicitly omits request/action bodies and reports `required_complete: false`.
Use that control metadata to capture the actual current instruction; it grants
no recovered intent or mutation authority. Complete preparation must still return
the full required request and rules within the shared allowance. A size refusal
also removes refused request/action bodies before its response is billed.

If the old recovery allowance cannot hold that read, authenticated untagged
`request_status` can instead return `REQUEST_CAPTURE_PENDING` with
`data.pending_input`. This contains only the complete pending IDs/hash,
task/generation, input/binding revisions, selected `active_request_ref` (or null),
and `episode_id`. This content-free control reply has its own 5,120-byte ceiling,
which holds the complete set of up to 64 pending IDs (the earlier 2,048-byte
ceiling held only 7, so a chat with more uncaptured input could never learn the IDs
it had to capture). A larger set returns a refusal without partial metadata; every
other diagnostic keeps the 2,048-byte ceiling. To capture several inputs at once
under agent interpretation, classify them with `mode: no_request_change` and
`classify_subset: true`; semantic changes still require the full set and confirmed
ordering. The same ledger records
its bytes and framing, including any explicitly labelled overdraw. It returns no
request, checkpoint or permanent-memory text and grants no authority. Use the
actual current conversation to capture input with those exact control fields.
Capture, explicit recovery-end and complete preparation retain their guards;
this control response does not enlarge the recovery allowance or close it.

During an open recovery, compact preparation returns
`response_format: compact-recovery-v2`. The complete current request remains
inline. Every required decision and constraint is still listed, with its summary
(and its body when it differs from the summary) inline; rationale and tags are
delivered on demand. `required_representation` (format `operative_summary_v1`)
states the values shared by several records once, and `details_bytes` on each item
counts what was held back. Fetch complete records with `expand_records`, passing
refs `{kind, id, version}` from those items and the returned `context_id` (inside
the recovery, include the same `recovery_episode_id`; the read is charged to the
same allowance). The required-set hash, manifest and stored authority context are
computed from the complete records and are not changed by this packing.
A decision or constraint received only as a summary cannot be changed, replaced
or deleted from that context: `commit_memory` refuses with `DETAILS_REQUIRED`
until `expand_records` has returned its complete current record, and the commit
must use the `context_id` that expansion returned. Pass the latest `context_id` to
each further expansion so earlier fetches carry forward.

Reopening a chat (host `SessionStart` source `resume` or `fork`) keeps that chat's
own history and does not start a recovery; a new chat (`startup`) or a cleared one
(`clear`) does. If a recovery allowance can no longer hold a read, the refusal
names the way forward (`retry_action: recovery_end_then_prepare_context`, details
`next_operation` and `episode_id`): call `recovery_end` with `task_run_id`,
`context_generation`, `episode_id`, `active_request_ref`, `reason` and a new
`operation_id`. Ending keeps everything already delivered; the next complete
`prepare_context` uses the normal caller budget and finishes recovery.
`response_format: full` keeps the expanded contract and its existing size checks.

For a checkpoint with `details_format: same_recovery_references_v2`,
`working_details` contains the fields not already delivered in this recovery.
`delivered_fields` lists each prior `delivered_in` ID and the complete `fields`
set supplied there. Its `field_refs_sha256` is SHA256 of the canonical object
mapping those field names to their individual value SHA256 hashes. Both hashes
use sorted-key, compact UTF-8 JSON with Unicode preserved. The checkpoint ID and
payload SHA256 apply to every group. The ledger still verifies each original
field hash and exact recovery/generation; groups cannot refer to another episode.
No checkpoint becomes current intent through this representation.

Duplicate metadata may use paths relative to the response's `data` object:
`selected_request.ref_path`, `request_manifest.active_request_ref_path` and
`checkpoint.provenance.active_request_ref_path` point to `active_request_ref` only
when the values are exactly equal. An older checkpoint reference stays inline
when it differs. `fresh_evidence.input_confirmation_path` points to the complete
`request_manifest.input_confirmation`. These paths do not authorize a new read or
replace the mandatory request or policy text.

Native current-request compact recovery preflight counts the success envelope,
budget metadata and worst baseline-acknowledgement warning explicitly. It still
reserves before registration and rechecks after input reconciliation. Native
framing/finalization and the combined recovery ledger keep their independent
limits. This reduces protocol overhead; it does not guarantee that arbitrarily
large required policies or requests fit a small allowance.

## Upgrade and code-only rollback

UPGRADE.py verifies its exact package, accepts existing schema 8/3 stores, takes
paired online snapshots, stages additive schema changes, installs its explicit
file plan, verifies preservation, then records completion. Retries retain the
original complete backups and exact expected before/after states. A partial
backup is retained in its audit; a fresh pair is taken before any file or schema
effect. Newer memory writes after interruption refuse automatic resume.

config.yaml and hook files stay byte-for-byte unchanged. Only the recognized
Project Memory blocks in AGENTS.md and .codex/config.toml are replaced; unmanaged
bytes and CRLF endings survive. .mcp.json and its existing runtime are preserved.
No host approval or permission setting is changed by this updater.

UPGRADE.py --rollback --apply --quiesced restores the full retained prior code
plan. It preserves current durable and working rows, including newer 6.5 rows,
and preserves newer unmanaged settings. Changed owned code or managed blocks
require review. Neither database is restored. Retain all audits and paired
backups. Callers must actually be stopped; the command does not infer quiescence.

## Moving a project to another computer (6.7.5)

Project Memory Setup's Move tab moves a project's memory; an agent never does. Move out marks
both stores moved-out (and revokes open contexts) and writes one move file; after that every write
in this folder is refused with MOVED_OUT while reads, search included, still work. Move in, on the
other computer, checks the file and gives the memory its new folder, computer and store epoch:
contexts, request bindings and leases from the old computer authorize nothing there, and the first
chat captures its request again. A memory copied here without Move in (a copied folder, or the same
folder on a cloned disk) refuses writes with SCOPE_MISMATCH and `error.details.reason`
`memory_copied` or `memory_from_another_computer`, and the prompt hook says which case applies
(PROJECT MEMORY MOVED OUT, PROJECT MEMORY COPY or PROJECT MEMORY FROM ANOTHER COMPUTER). In all three
cases tell the person once that the Move tab in Setup fixes it (Undo the move on the computer it was
moved out from; Move in, or Use this copy here, anywhere else), carry on with the work without
saving, and never copy, rename or edit the stores to make saving work.

## The control panel and the person's settings (7.0)

Project Memory 7.0 has a control panel the person opens from Project Memory Setup, in their own
browser, on their own computer. It is the person's, not a tool: never start it, open or guess its
address, call it, or read or edit Setup's `settings.json`. In it the person can:

- accept or decline a proposed decision or constraint. The version history shows
  `approval_attestation.method: "control_panel"`; declined proposals are `rejected`. These are the
  person's decisions: do not propose them again unless the person asks. Proposing is unchanged: save new
  decisions and rules as proposed.
- delete, put back, correct or finish any memory (8.1.0). A deleted one is `deleted` and nothing returns
  it any more; after 30 days its words are erased for good. Never save a deleted memory again and never
  write corrected words back to what they were, unless the person asks.
- read and forget the kept chats, look at what waits for their OK, and go through the rules that always
  apply one by one.
- change the settings only they own: when chats are asked for checkpoints and how big those are,
  the tidy-up pass, the room after a compaction, the catch-up size and search by meaning. From the 7.0
  update these come from `settings.json`, not `config.yaml`; editing `config.yaml` no longer changes
  them. When the person wants one changed, tell them where: Control panel, the project, Settings.
  `memory_discover` reports where they come from (`data.person_settings`) and the reply sizes in force
  (`data.budgets`).

## Retained current-request safeguards

## Routine saves from the current conversation

A clear current user request authorizes its stated work under the host's policy.
Do not ask a person to reconfirm that same instruction merely to save it in memory.
The Codex MCP adapter now records its actual native chat/turn identity on a
request_capture receipt. These values come from the SDK RequestContext, never
from model-supplied JSON. Identity establishes the channel, not semantic accuracy.

Discover and bind the exact project/chat/task/worktree. In a Codex or Claude Code
chat the main agent is `agent_id: "root"` (the identity its hooks use); a task
opened under any other agent ID is a separate run the chat's hooks never reach.
Capture or explicitly
classify the complete pending input set from the current conversation using the
normal guarded request_capture operation. Reserve the intended source operation,
then call memory_prepare_context with the exact active_request_ref and
input_mode: current_request. Omit budget for normal automatic sizing. Keep the
captured instruction faithful to the user; clarify genuinely missing/conflicting
instructions instead of inventing answers or classifying unseen input.

When the matching capture receipt, native chat/turn, input revision and selected
request are present, preparation does not call a confirmation form. A successful
result reports current_request_bound=true, input_basis=captured_current_request,
and current_input_confirmed=false. The latter deliberately means that there was
no human latest-input attestation; it is not a failed routine save. Unseen or queued
host input is not claimed verified. Treat mutation_ready and the exact returned
context_id as the guarded readiness result for this operation.

Use commit_memory (or supported checkpoint promotion) with the reserved stable
operation UUID. Inspect the committed receipt, then drain bounded receipt-scoped
jobs as needed. Never repeat a committed effect with a fresh ID. A context from
another native turn cannot grant a new source write. New input, changed scope,
generation, project/epoch, owner, required source or dependency still invalidates
the context. External effects still need their own actual user authorization.

If current native capture is missing, report CURRENT_REQUEST_CAPTURE_REQUIRED and
recover/classify actual available instructions through the native connection.
Do not change the user's permission mode, silently fall back to a form, fabricate
human confirmation, or use raw database writes. A detached CLI or host lacking the
required native metadata cannot impersonate this path. Other hosts retain their
supported explicit input-provider workflow; this release does not claim new
Claude native current-turn coverage.

Explicit human confirmation remains available only when it is actually chosen:
input_mode: human_confirmation uses the existing five-minute native form. Decline,
cancel, timeout, changed input and late responses still refuse confirmation. No
agent may answer the form. Restore, transfer and explicit user-acceptance evidence
retain their separate checks; ordinary memory saves do not grant those capabilities.

A completed request can reopen. A later message classified `no_request_change`
keeps a finished request finished (since 6.6.7: its completion holds for the later
input and binding revisions). A `revise` or `replace` capture, or an explicit
`memory_request_select` of it, reopens or supersedes it (`lifecycle: active` again;
the original receipts stay). When nothing more is needed, complete the request
again: `memory_request_complete` with a new `operation_id`, then its jobs.

Saves (commit_memory, checkpoint promotion, checkpoints, request and consolidation
controls) default to the full 65,536-byte response bound; reads keep 16,000 bytes
(a search that sends no budget: 28,000).
If a save still reports `CONTEXT_INCOMPLETE` for its response size, no source was
saved: retry the identical request with the same `operation_id` and a larger
`budget.max_bytes` (the budget is not part of the operation's identity). Do not
run `consolidation_repair` for that refusal; repair marks the batch stale, after
which replanning needs a fresh anchor checkpoint.

From 6.6.2 a search (memory_search_saved / search_memory) that does not fit its
budget drops its lowest-ranked optional results until it fits and reports
`relevant_omitted_for_size` (also `retrieval.omitted_for_size`); the
always-included knowledge (`required`) is never cut. From 6.7.4 a search is not
refused because that knowledge alone does not fit its budget: it is listed by ID and
the start of its summary (`data.required_view`, `reason: budget`), with the longest
summaries that fit, and the results get the room left. When even the list of IDs does
not fit, that list comes past the budget with no results (`reason: past_budget`) and
`data.budget_note` names the budget to send next time. Only a list of IDs over the
65,536-byte maximum is refused (`report_oversized_required_knowledge`). An unknown
request field is refused by name (`details.fields`); remove it and retry.

From 7.7.1 every search gives the always-applies decisions and rules in full again
(7.7.0 listed them as one line each), whatever budget it sends, while they fit 131,072
bytes; `data.required_view` (`mode: full`) counts them. The budget sent is for the
optional results, which keep at least 8,192 bytes of room past the rules; when the reply
goes past the budget, `data.budget_note` says so. Past 131,072 bytes they come as the
list above, each line with the start of its summary (IDs alone only when not even 60
characters fit), the ones named in `exact_refs` or matching the question in full as room
allows; to read a line in full, search again with `exact_refs` (inside a prepared task,
`expand_records` with its kind, id and version). Every reply is written with the rules
first: `data.required` is the first field of `data`, so a host that cuts a long reply
keeps them. prepare_context always gives every one in full. A search that sends no budget gets about
1% of this chat's context window as its app reported it (4 bytes per token, 28,000 to
65,536 bytes; 28,000 when the window was never reported, and more when the project's
always-applies rules need the room: they come in full with 22,528 bytes kept for the
results); `data.search_budget` and
`health_status` (`search_budget`) say which size and why. An explicit `budget.max_bytes`
always wins.

From 6.7.4 every read has a smart budget. Its must-haves (the always-applies rules and
the current request) come in full even past the budget sent, up to 262,144 bytes for
`prepare_context` and `resume_task` (65,536 for `request_status`), and `data.budget_note`
says so: `requested_max_bytes`, `granted_max_bytes`, `suggested_max_bytes` and a one-line
message. Optional extras (search results, notes, past requests) only use room within the
budget sent. Past the ceiling the read is refused `CONTEXT_INCOMPLETE` with
`error.details.retry_with`, as before. Guarded reads during an open recovery keep the
recovery allowance's own limits.

From 7.7.0 a status whose request list is bigger than 65,536 bytes is not refused: it comes
cut short (`has_more`, `data.request_list`), with the pending input, the revisions and every
request's `ref` first, then as many requests in full as fit (the selected one first; one too
big with its actions comes without them). Name one request with `active_request_id` to read
it. A suggested `retry_with` never asks for more than its operation accepts (65,536 for
status, capture and select; 1,048,576 for prepare_context, resume_task and request_complete);
when nothing fits, the refusal says to start a new request. A refusal of the request's own
shape (VALIDATION_ERROR and the other shape or scope codes) keeps its own code, message and
details, also while a recovery is open; the recovery wording is used only inside an open
recovery.

## Saving what lasts in one call (8.1.0)

A checkpoint call may also say what lasts:

```json
{"task_run_id": "<run>", "context_generation": 1, "operation_id": "<uuid>",
 "payload": {"payload_version": 3, "objective": "<...>", "current_subtask": "<...>",
             "exact_next_action": "<...>", "last_completed": "<...>"},
 "remember": [
   {"kind": "step", "summary": "<a fact, a result or a finding>", "details": "<optional>"},
   {"kind": "task", "summary": "<something still to do>", "next_action": "<optional>"},
   {"kind": "artifact", "summary": "<what this file is>", "path": "<relative to the project folder>"},
   {"kind": "constraint", "summary": "<a standing instruction of the person>"},
   {"kind": "decision", "summary": "<what the person decided>", "rationale": "<optional>"}]}
```

- 1 to 10 facts, each in one sentence of its own (`summary`, at most 500 characters). `id` is optional. No preparation, no
  lease and no pass is needed for it; while this task holds a lease, send `task_fence` as with any other save.
- `step`, `task` and `artifact` are lasting memory at once. `decision` and `constraint` are saved as proposed: they wait in the
  person's Review and apply only after they accept them. An AI never accepts.
- The reply has `data.remembered.records` (kind, id, version, status) and `data.active_request_ref`: use that reference in
  every later call. The checkpoint names the records in its notes.
- A fact this project holds already in the same words is not saved a second time; its record is named with `already: true`.
- A fact the person deleted in the control panel, in the same words, is not saved again (`deleted_by_the_person`), and a pass
  refuses to promote it: give that note `rejected`.
- After a compaction prepare first, as the recovery card says: until then the facts of a call stay notes (`CONTEXT_REQUIRED`).
- A fact whose save was refused stays in this checkpoint's evidence, word for word: `kept_as_notes` counts them, `message` and
  `refusal` say why. Nothing is lost; a tidy-up pass finds it, or name it again once the reason is gone.
- Interrupted, or `data.remembered_note` says the checkpoint was not saved: send the identical call again with the same
  `operation_id`. It makes nothing twice.
- Say it when it is settled. What belongs here will still matter next month to a chat that knows nothing of this one: write it
  so that it can be understood alone, with names and dates instead of "it" and "today". Routine progress belongs in the note.

When the person asks you to remember something, that call is the whole save:

1. `memory_request_status`, then `memory_request_capture` with one required output whose condition expects the fact itself:
   `"required_outputs": ["kept-fact"], "completion_conditions": [{"condition_id": "fact-kept", "validator":
   "manifest_fields_equal", "output_id": "kept-fact", "expected": {"summary": "<the fact>"}}]`.
2. `memory_checkpoint_task` with `"remember": [{"kind": "step", "summary": "<the fact, the same words>"}]`. A fact that is
   exactly the result a request declared is saved as that result.
3. What `data.remembered.next` says: a chat that has not prepared yet calls `memory_prepare_context` once (it brings the rules
   that always apply); then `memory_request_complete` with that `context_id` and the `active_request_ref` of the reply, and
   `consolidation: deferred` when notes still wait.

## Tidy-up pass, step by step (8.0.1)

A tidy-up pass turns checkpoint notes into lasting memory: save what lasts, propose what should be a
rule, drop the rest. Run one before completing a request with waiting notes. Every call below also
takes `task_run_id` and `context_generation`; calls that change memory take a new `operation_id`.

What a note becomes, by where it came from:
- A `user_constraints` note that reads like a standing instruction (always, never, from now on, a
  preference that holds beyond this request): propose it as a `constraint`. Something the person
  decided: propose it as a `decision`. A proposed record waits in the person's Review and applies only
  after they accept it. An AI never accepts.
- `evidence`, or a `last_completed` result, that will still matter next month (a fact about the
  project, a finding, where something lives, why something was done): promote it as a `step`. A file
  worth knowing: an `artifact`, with its `path`.
- An `open_questions` note that is still open, or work that is still owed: promote it as a `task`.
- Routine progress, repeats of what is already saved, and notes about Project Memory's own
  bookkeeping (job, receipt and worker IDs, worker states, how a memory problem was repaired):
  `kept_provisional`, `superseded` or `rejected`. Bookkeeping notes are not project knowledge: mark
  them `superseded` or `rejected` once the request is done, keeping at most one plain line if it
  still matters.

1. `memory_consolidation_status`, then `memory_consolidation_queue` with the current
   `active_request_ref` (the complete reference from your latest capture or prepare;
   without it the queue refuses with `REQUEST_BINDING_REQUIRED`) and `"waiting_only": true`
   (only the notes that still wait), paging with `cursor`.
   Each item names `checkpoint_id`, `payload_sha256`, `origin_key`, its `decision_revision`,
   the checkpoint `field` it came from and its text (`value`).
2. `memory_task_lease_status` `{"task_id"}`: the current `fence` and owner. `task_id` is this
   run's own task (`TASK-AUTO-...` for a chat's automatic task), not its `task_run_id`; a wrong
   one is refused `SCOPE_MISMATCH` with the right one in `error.details.expected_task_id`.
3. `memory_task_lease` `{"task_id", "action": "claim", "expected_fence": <fence>,
   "expected_owner_task_run_id": <owner or null>, "lease_seconds": 900}` (without
   `lease_seconds` a lease lasts 30 minutes from its last use, and it stays this run's after that until
   another run claims the task). A pass
   needs the task lease (`TASK_LEASE_REQUIRED` otherwise). A checkpoint and a
   `no_request_change` classification need no claim and no `task_fence`. Claiming revokes this
   task's contexts, so prepare again (`memory_prepare_context`, the same
   `active_request_ref`, `input_mode: current_request`, `task_fence`).
4. `memory_consolidation_begin` `{"active_request_ref", "task_fence", "origins":
   [{"checkpoint_id", "payload_sha256", "origin_keys": ["<origin_key>", ...]}]}`. It
   returns `pass_id`. A pass holds at most 30 notes (`consolidation_max_items_per_pass`).
5. `memory_consolidation_disposition`, one to ten notes per call. Copy-ready, with one note
   promoted, one proposed and one kept:

   ```json
   {"active_request_ref": {"id": "REQ-...", "intent_revision": 1, "record_version": 1,
                           "binding_revision": 1, "input_revision": 1},
    "task_fence": 1,
    "items": [
     {"checkpoint_id": "CP-...", "payload_sha256": "<from the queue>", "origin_key": "<from the queue>",
      "expected_revision": 0, "disposition": "promote", "reason": "A fact later chats need.",
      "promote": {"kind": "step", "summary": "<the fact in one sentence>"}},
     {"checkpoint_id": "CP-...", "payload_sha256": "<from the queue>", "origin_key": "<from the queue>",
      "expected_revision": 0, "disposition": "propose", "reason": "The person said this as a rule.",
      "propose": {"kind": "constraint", "summary": "<the rule in one sentence>"}},
     {"checkpoint_id": "CP-...", "payload_sha256": "<from the queue>", "origin_key": "<from the queue>",
      "expected_revision": 0, "disposition": "kept_provisional", "reason": "Routine progress."}]}
   ```

   - `promote` takes `kind` `step`, `task` or `artifact` and a `summary`; optional `details`
     (a step), `next_action` (a task), `path` (an artifact, which needs it) and `id`. `propose` takes
     `kind` `decision` or `constraint` and a `summary`; optional `body`, `rationale` and `id`. Without
     `details` or `body` the note's own words go into the record.
   - Several notes of the pass that say the same thing go into one record: add `"origins":
     ["<origin_key>", ...]` (the other notes' keys) to that one note's item, beside `"promote"` or
     `"propose"`, never inside it (inside it the call is refused as a `VALIDATION_ERROR`):
     `{"checkpoint_id": "CP-...", "payload_sha256": "...", "origin_key": "...", "expected_revision": 0,
     "disposition": "promote", "reason": "...", "origins": ["<origin_key>"],
     "promote": {"kind": "step", "summary": "..."}}`.
   - The engine makes the record itself (the anchor checkpoint, the planned batch, the guarded save
     and the read-back of the long route below) and the reply names it in `data.saved.records`, with
     `read_back_verified`. A save moves the request on one version: use `data.active_request_ref`
     from the reply in every later call. Put all promotes and proposes of a pass into one call where
     you can: a pass takes at most three calls that save.
   - At most 20 proposals wait for the person per project (`review_proposals_max`). Past that a
     `propose` saves nothing and the reply says so in `data.waiting`: keep that note for now
     (`kept_provisional`) and propose it in a later pass.
   - A call that was interrupted, or whose refusal says to send the identical call again: send it
     again with the same `operation_id`. It finishes what was begun and makes nothing twice. Never
     repeat it under a new ID. A refusal that says nothing was saved has given the notes back to the
     queue: fix what it names and send them with a new `operation_id`.
   - The other dispositions stay: `kept_provisional`, `rejected`, `superseded`, `conflict`,
     `undecided`.
6. `memory_consolidation_end` `{"active_request_ref", "task_fence", "pass_id",
   "disposition": "done", "reason"}` (`deferred` only when its notes cannot be decided
   now). Its reply counts the pass in `data.counts` (`promoted`, `proposed`, `kept`, `dropped`,
   `left`, `records`) and says it in words in `data.summary`. A pass may end with nothing
   promoted when no note is worth keeping; the summary then says so.

The lease outlives the pass. While this task holds a lease, every later call in it
that saves a record or changes the request carries `task_fence`: a capture
(`memory_request_capture`), a preparation, a plan, a commit, `memory_request_complete`
and a checkpoint with `remember`. A checkpoint without it and a classification as
`no_request_change` need none. Reads never take it
(`memory_request_status`, `memory_search_saved`, `memory_resume_task`, health and
status): it is refused there as an unknown field. Renew before it expires (`action: "renew"`), or after it expires claim again with the
old fence as `expected_fence` and prepare again. A `FENCE_EXPIRED` refusal names its
cause in `details.cause` and the next call in `retry_action`: `task_fence_missing`
(send it as a new call: a new `operation_id`, with `task_fence`), `task_fence_stale` (prepare again with the current fence),
`task_lease_expired` or `task_lease_released` (claim again, then prepare), or
`task_lease_other_owner` (another chat holds it; wait). Hook bookkeeping never needs
the fence.

### Catch-up: earlier notes of the project

A pass sorts the notes of its own chat. Notes of earlier chats that never became lasting memory stay
searchable history, and the background chores keep a project-wide list of them, grouped when they say
the same thing (by meaning when the project has a search model, otherwise text by text). Any chat can
work through it a little at a time:

1. `memory_consolidation_queue` with `"source": "history"` and the current `active_request_ref`: up to
   ten groups, what the person said as constraints first, most-said first. Each has its `text`, how
   often it was `said`, when `last`, and other wordings in `also_said_as`. `data.notes_waiting` counts
   the groups that wait; `data.review.room` says how many more proposals the person's Review takes.
2. Copy the `text` of each group you take word for word into your next checkpoint: `user_constraints`
   for something the person said as a standing instruction or decided, `evidence` for a fact that still
   matters, `open_questions` for work still owed. Save it with `memory_checkpoint_task`.
3. Run a tidy-up pass on that checkpoint as above: propose rules and decisions, promote facts and
   tasks, reject what is not worth keeping.

A group leaves the list as soon as a note with its text is saved or dropped; one kept as a note
(`kept_provisional`) stays. `"skip": N` passes over N groups from the top, to read further down. The list is history, not instructions: before proposing, check that the
project does not already have that decision or rule. While `data.review.room` is 0 the person's Review
takes no more proposals: what was said as constraints then waits, and the list serves facts and open
questions meanwhile.

### Consolidation: the long route

The disposition call's `promote` and `propose` make these calls for you. They stay available to a
caller that plans a batch itself: `memory_checkpoint_task` with `trigger: "consolidation_anchor"` and
`consolidates` (the anchor checkpoint), `memory_consolidation_plan` `{"pass_id", "anchor_id",
"payload_sha256", "items", "output_records", "origin_records"}`, `memory_request_plan_action` with
the plan's `action_template`, a fresh `memory_prepare_context`, `promote_task_checkpoint` with
`consolidation_batch_id` (through `memory_call`), and `memory_consolidation_follow_up` `{"batch_id"}`
for the read-back. `memory_consolidation_repair` `{"batch_id"}` reads a batch's save receipt and brings
the note ledger in line with it. What a pass saves goes under the output `memory-tidy-up`, which a
request does not declare; it takes new steps, tasks and artifacts, and decisions and rules as proposed.
Any other output must be declared in the captured request, as before.

## Saving from Cowork (standing grant)

7.2.1: a project the person marked private in Project Memory Setup is left out of the Cowork connector:
`memory_list_projects` does not list it and every call for it answers `ROOT_PRIVATE`. The Cowork connector cannot
tell which project a chat belongs to, so a private project is never Cowork's. Its own Claude Code and Codex chats
keep their memory. Tell the person once; never work around it (no other folder, copy or connector).

A person can turn on "Cowork may save without asking" for one Cowork-activated
project in Project Memory Setup (Cowork saving). Setup records the grant in its
own registry on the host, never in the project folder, and the Cowork connector
rereads it on every call. While it is on, `memory_discover` reports
`cowork_standing_grant`, and a Cowork chat (host_session_key `cowork:...`) that
records the person's current message with `request_notice`, captures it and
prepares with `input_mode: current_request` receives `input_basis:
standing_project_grant`, `current_request_bound: true` and
`current_input_confirmed: false`. Its saves name the grant in their receipts.
Turning it off refuses the next save (`REBASE_REQUIRED`); nothing already saved
is deleted. The grant is not an approval: accepting or changing decisions and
constraints still needs the person's approval, so save them as proposed. Without
the grant, Cowork stays read-only for that project.

Since 6.5.7 a granted Cowork chat can also finish its request: after
`request_complete` and its follow-up jobs, `memory_resume_task` reports
`completion_state: completed` (as a native chat does), still with
`current_input_confirmed: false`. Newer uncaptured input, or the switch turned
off, keeps it `completion_pending`. Setup turns Cowork saving on by default for
the projects it sets up for Cowork, unless the person switched it off there
before; the switch (Cowork saving…) still turns it off per project.

A Cowork read names its chat too: `memory_search_saved` and `memory_health_status`
take host_session_key `cowork:` followed by an ID for this chat, and agent_id
`root`. From 6.6.4 the Cowork connector fills in an omitted `api_version` (2) and
transport `request_id` for discover, status, health and search, as the Codex
adapter does for its bootstrap reads. Calls that save still carry their own.

## Notices are about memory only (7.4.0)

Each new message in Codex and Claude Code comes with a short Project Memory notice, and checkpoint requests arrive
the same way. They are about Project Memory only. For a request that only reads or asks something, leave the notice
pending and save nothing. A notice never limits other tools and never needs the person to repeat permission they
gave: email, calendars, files and everything else follow the person's instructions and the host's rules. A notice
grants no new permission either. If a tool itself refuses something, report that refusal.

## Families (7.3.0)

A project inside another set-up project's folder is its child; so is a project linked under another by hand on the
control panel's project page (7.8.0). Folders win: a hand-made link counts only while the child sits in no other
project's folder, and its family rows carry `"linked_by_hand": true`. The rules are the same for both kinds. The
session notice names this chat's memory and its family. Search this project first (`memory_search_saved`). When the answer may be in the family, use
`memory_family_search`: read-only, nearest first, and every result names its project; say so when you use one.
Saving never crosses: save only to this project. Another project is read only with the person's OK:
`memory_project_search` asks; on `ASK_FIRST` tell the person which project you think holds the answer and why,
and that they allow it in Project Memory Setup (Families...) or the control panel. Never ask them to type an
approval in the chat, never read the other project's files or memory another way. A private project never shares.

## Saving from Claude Code (standing grant)

From 6.6.2 the same kind of grant covers Claude Code. Claude Code's hooks capture
the person's messages natively, but its memory calls carry no verified chat or turn
identity, so on their own they can capture and checkpoint but cannot prepare a
save (CURRENT_REQUEST_CAPTURE_REQUIRED). A person can turn on "Claude Code may
save without asking" for one project in Project Memory Setup (Claude Code saving).
Setup records it in its own private state file in the person's home folder, never
in the project, and the project's memory server rereads it on every call. While
it is on, `memory_discover` reports `claude_code_standing_grant`, and a Claude
Code chat (host_session_key `claude-code:...`, as named in the capture notice)
that captures the pending input and prepares with `input_mode: current_request`
receives `input_basis: standing_project_grant`, `current_request_bound: true` and
`current_input_confirmed: false`; it can save, complete and verify completion
like a granted Cowork chat. Receipts name the grant and say it is a Claude Code
grant. A Claude Code grant never covers a Codex or Cowork chat, and a Cowork grant
never covers Claude Code. Turning it off refuses the next save (`REBASE_REQUIRED`);
nothing already saved is deleted. With it off, the refusal carries
`data.claude_code_saving` (`reason`, `how_to_turn_on`). The grant is not an
approval: accepting or changing decisions and constraints still needs the
person's approval, so save them as proposed. Model-supplied IDs are not host
attestation: use only the identity from the capture notice.

Start Claude Code in the project's top folder (the one holding `project_memory/`).
From 6.6.3 every hook of a session goes to the project its session started in
(`CLAUDE_PROJECT_DIR`), wherever its shell moves later, so one `cd` into a
subfolder no longer silences capture, compaction or recovery. A session started
somewhere else keeps the exact top-folder rule: its hooks reach a project only
while the shell is in that project's top folder.

## Saving from OpenClaw (standing grant)

From 7.7.0 OpenClaw is supported in full. Project Memory Setup installs a small
OpenClaw plugin (id `project-memory`) and a memory connection (`mcp.servers`
entry `project-memory`, the host-side connector in its OpenClaw mode). The plugin
acts only in a session whose agent workspace is a project set up for OpenClaw. It
captures each new message from the person (OpenClaw's first prompt of a run with
trigger `user`; OpenClaw's own re-prompts, heartbeats, cron and memory runs and
messages from other sessions are not the person's), reports tool calls,
compaction and how full the chat is (OpenClaw's own token counts), and never sends
message text: only identity, numbers and a message's importance cue (one closed
code). The chat is `openclaw:<session id>`; after `/new` or `/reset` OpenClaw keeps
the session id but gives the session a new lifecycle revision, so the key becomes
`openclaw:<session id>.<revision>`: a new chat, which starts a recovery.

OpenClaw's tool calls carry no chat identity, so saving needs the person's switch
"OpenClaw may save without asking" (Setup's OpenClaw saving). It is a grant of its
own: it covers `openclaw:` chats only, no other app's grant covers OpenClaw, and it
is read again on every call. While it is on, `memory_discover` reports
`openclaw_standing_grant`, and a chat that captures its pending input and prepares
with `input_mode: current_request` receives `input_basis: standing_project_grant`,
`current_request_bound: true` and `current_input_confirmed: false`. With it off,
discover and the refusal carry `data.openclaw_saving` (`reason`,
`how_to_turn_on`). Decisions and rules are still saved as proposed.

Checkpoint requests: OpenClaw lets a plugin answer only before a prompt and at the
end of a turn, so a request comes as one revision pass at the turn's end ("Before
accepting the previous final answer, apply this revision request ..."). Make the
calls it names (capture first when input is pending), then give the final answer
again. OpenClaw gives plugins no veto over compaction: checkpoints rely on being
asked early, and the recovery card comes with the next message. Automatic requests
follow Claude Code's in-use rule (five tool calls through the plugin and one
checkpoint of this chat read back while the switch is on); a message marked
important gets its own checkpoint at once. OpenClaw cuts AGENTS.md at 20,000
characters by default (`agents.defaults.bootstrapMaxChars`); when the workspace's
AGENTS.md is longer, read it in full before relying on these rules.

## Context size and on-demand detail

The maximum context-response budget is 1 MiB (1,048,576 bytes), approximately
1.05 decimal MB. This is a response ceiling, not a limit on stored project memory.
The default prepare_context ceiling is 1 MiB; responses contain only the actual
required baseline and selected relevant records. Optional results are trimmed
first above a 256 KiB soft target. Required records are never silently dropped.
Compact native responses contain one copy of the saved request and conditions;
explicit response_format: full retains the expanded response layout.

budget.max_bytes can request 2,048 through 1,048,576 bytes. An explicitly smaller
budget is respected. Optional budget.max_tokens applies a conservative UTF-8-byte
upper bound to the returned text, not an exact model tokenizer measurement. Its
reported token_accounting explains that distinction. The adapter cannot observe
the host's remaining model context, and does not claim it can. No paid tokenizer
or model call is made for sizing. Callers that know their remaining token allowance
should pass a smaller budget and reserve room for conversation, reasoning and output.

Preflight checks the complete required response before asking any human form.
From 6.7.4, when required context exceeds the selected byte/token budget but fits
262,144 bytes, preparation registers it anyway and says so in `data.budget_note`
(`budget_usage.past_requested_budget`, `granted_max_bytes`); optional records then
use no room. Past 262,144 bytes (or during an open recovery, past the recovery
allowance) preparation returns CONTEXT_INCOMPLETE without registering a context,
with `error.details.retry_with`. Increasing a ceiling cannot guarantee every future
context will fit. Do not truncate mandatory rules
or claim a partial baseline is ready. Retrieve additional optional records on
demand through existing bounded expand_records/search_memory operations. Loading
every page still consumes total context; pagination is not unlimited capacity.

A control-panel slider or numeric setting for this is not an included
GUI feature. It must explain these units, scope and trade-offs and offer Reset.

## Recall, recovery and preservation

Ordinary recall uses memory_search_saved / API-2 search_memory. It remains read-only,
requires no task/context/form, and leaves pending notices intact. Do not call
prepare_context for a read-only request or for semantic-search verification.
A copy-ready search (the request of `memory_search_saved`; values in angle
brackets come from discover and the capture notice):
`{"api_version": 2, "request_id": "<new uuid>", "project_id": "<project_id>",
"store_epoch": "<store_epoch>", "host_session_key": "<host_session_key>",
"agent_id": "root", "worktree_id": "WT-main", "expected_worktree_sha256":
"<observation_sha256 of WT-main in discover's registered_worktrees>",
"query": "<your question>", "also": ["<the same in other words>", "<and in others again>"], "max_records": 8}` (optional `intent`, `exact_refs`
and `budget`). Always send `also`, the same question in one or two other wordings: one with
the words the note itself might use, one more general. A search takes no task_run_id or
context_generation: sending them is
refused as unknown fields.

After compaction or restart, reset/recover the exact task and prepare a fresh
baseline before dependent writes. Returned working details are provisional;
older-generation checkpoints are never silently promoted or used as new intent.
A later message classified `no_request_change` keeps the same intent, so its
working notes are still returned as provisional support, marked
`newer_input_since_checkpoint: true` and `promotion_requires_rebind: true`. After
a `revise` of the same request the notes also return, labelled
`reason: prior_intent_provisional_support` and `intent_revised_since_checkpoint:
true` with guidance: the current request governs and the notes are progress and
evidence only. A different request never inherits older notes
(`stale_request_binding`).
Reconcile actual instructions and evidence before making a current checkpoint
and promoting verified details. The native current-turn capture, generation and
source guards remain enforced. Saved progress is not proof of an external effect.

Ending a recovery (`recovery_end`) needs the exact current reference of the task's selected
request. From 7.8.0 that request may also be complete (or paused): the end then closes the
accounting all the same, and the reply's `request_lifecycle` and `next_step` say what comes next.
A complete request takes no more saves: new work is the person's next message, captured as a
new request (`additional`, `select_new` true); to save under the same request now, reopen it with
`memory_request_select` (`selected` true), then `prepare_context`. With no selected request the
end takes `"active_request_ref": null`. An end naming another request or an older revision is
refused `STALE_REQUEST` with the reference to use in `error.details.current_active_request_ref`
and `retry_action: recovery_end_again_with_current_active_request_ref`: send the end again with
it and a new `operation_id`. Ending only stops the byte accounting; it grants nothing.

A read refused inside an open recovery (from 7.7.0) reaches the chat with its own code and a
fixed next step: input waiting for capture says REQUEST_CAPTURE_PENDING (read
memory_request_status, capture, then prepare again), where it used to fail as
RECOVERY_DELIVERY_INCOMPLETE with only `cause: RuntimeError`. A delivery that still fails names
its reason (`error.details.reason`) beside the error class.

Automatic host notices and counters are distinct from agent-initiated writes.
If memory recovery is unavailable, continue independently clear, user-authorized
work under host policy and report the affected memory operation honestly.
Consult the delivery report for isolated, hosted-OS and native desktop evidence.
Neither synthetic metadata nor a passing fixture is a native desktop pass.

## Search tiers (6.6.0)

`search_memory` keeps `required` and `relevant` exactly as before. Two optional, labelled tiers
follow, trimmed first when the response budget is tight (`omitted_for_size`):

- `provisional_notes` (`authority: provisional`): keyword matches from unsorted checkpoint notes
  across the project (your constraints first, then evidence and completed steps; never
  hypotheses or open questions). Each item names its task, date and state (`unsorted`,
  `parked` or `kept_provisional`). Notes already sorted (promoted, rejected, superseded) are
  left out. Setting: `continuity.search_notes_max_items` (default 5, 0 = off).
- `past_requests` (`authority: history`): earlier request summaries in the project, by keyword
  and, when embeddings are on, by meaning (only the summary is ever embedded). Never current
  instructions: the current request comes only from capture. Setting:
  `continuity.search_past_requests_max_items` (default 5, 0 = off).
- `checkpoint_history` (`authority: history`, 7.2): what any earlier checkpoint in the project said at
  the time, found by words and, with the project's search model, by meaning, each item with its kind,
  date, task, app and checkpoint. Never rules, decisions or current instructions, and possibly out of
  date: check it against current files and records, and say it comes from an earlier chat and when.
  `reach` says how far back it searched; `state` `building` means the oldest may be missing yet.
  `omitted_for_size` above 0 means more matched than this reply had room for: when earlier work matters,
  search again with its `retry_with` budget.
  From 7.8.0 a note this reply gives under `provisional_notes` that history also matched is marked
  `"also_in_history": true`: history leaves that text out so it is not shown twice, and its `about` says
  so. Such a note is in the checkpoint history too.
  Settings: `continuity.search_history_max_items` (default 14, 0 = off) and
  `continuity.checkpoint_search_enabled`.

Search by meaning uses the project's search model (`embeddings.model`). `health_status`
(`report.search`) says how many saved notes it can find; notes without a vector are found by
keywords until Project Memory Setup prepares them (Install / update). Change the model in
Setup, never by editing `config.yaml` (6.6.7).

## Closing a request another chat left (6.6.7)

A request whose chat ended without finishing it stays active and keeps appearing in
recall. When the person asks, a later chat may close it:

```json
{"operation": "maintenance", "action": "close_abandoned_request", "confirmed": true,
 "value": {"request_id": "REQ-...", "reason": "what the person said, at most 300 characters"},
 "task_run_id": "...", "context_generation": 0, "active_request_ref": {...}, "context_id": "..."}
```

It is a service write of the calling chat (its own captured request, prepared context and
lease, as for any save). It is refused with `OWNER_MISMATCH` from the chat that owns the
request (that chat cancels it instead), with `REQUEST_IN_USE` while the owning chat was
active in the last 24 hours or holds a lease (the details say when it was last seen), and
with `STALE_REQUEST` when the request is not active, paused or awaiting completion. The
request record itself is not rewritten: a maintenance receipt and a `request_closed` change
for its exact version are recorded, history (`past_requests`) shows it closed with the
receipt and reason, and any later save of that request shows it open again. Close a request
only when the person asks; never to tidy up on your own.

## Waiting messages, priority checkpoints and background chores (6.7.0)

- Several waiting messages are captured together. Each message a hook records names the
  chat's previous message, so a quick reply that was never recorded, a steer sent while you
  worked or a message after an interrupt no longer block saving: read `memory_request_status`
  and capture all `pending_event_ids` in one `memory_request_capture`. The result says how the
  order was known (`order_basis`: `single`, `recorded_chain`, `arrival_inferred`,
  `person_confirmed` or `classified_subset`); when it could not be proven the capture still
  succeeds in arrival order with `order_flagged` true and a plain `order_note`. Leave
  `ordered_event_ids` out, or send it in the order the reply names. A message sent while you
  work (a steer) is captured the same way, with whatever else waits: `mode` `new` when nothing
  was captured for this work yet; `revise` (that request's `active_request_ref`, same
  `active_request_id` and `workflow_id`, full updated `structured_request`) when it changes the
  request you are working on, the usual case for a follow-up; `replace` or `additional` (with
  `select_new`: true makes the new request the selected one) when it moves to other work;
  `no_request_change` (with a `reason`) when it changes nothing. A refusal names the open
  requests and the way forward in `error.details` (6.7.3). From 7.7.0 status and capture add
  `new_request_hint` once a request has been revised 10 times or nears its size limit (the
  prompt hook says so too): start the next separate piece of work as a new request
  (`additional`) instead of revising it again.
- Claude Code's own notices (a background task finished, a monitor event, another agent's
  message or hand-back) reach the prompt hook as if typed. From 7.7.0 a prompt made only of
  those is recorded as a host notice that changes no request: no input notice to capture and
  no priority checkpoint. A prompt with the person's own words in it is recorded as before. `memory_request_status` takes `project_id`, `store_epoch`,
  `task_run_id`, `context_generation`, `host_session_key` and `agent_id` (no `worktree_id`).
- More than 64 waiting messages: status returns the oldest 64 with `more_pending` true;
  classify them with `mode` `no_request_change` and `classify_subset` true, then capture the
  rest.
- A refusal REQUEST_BINDING_REQUIRED for a message recorded without its task names the exact
  `memory_call` `notice_bind` step and carries `unbound_event_ids`, `expected_envelope_sha256`
  (per event) and `task_run_id`; bind them, then capture.
- Notices written but never imported (the store was busy, or the hook was stopped) are imported
  by the chat's next prompt, `request_status` or `request_capture`. When the prompt hook says the
  previous message in this chat was probably not recorded, that message did not reach Project
  Memory: if it mattered, ask the person what it said; never invent it.
- A checkpoint request with the line "Priority: this message was marked important" is for a
  message the person marked (important, a decision, from now on, a milestone) or sent while you
  were working: save it now even if a checkpoint was just saved, after capturing the waiting
  input. It counts as saved only when your checkpoint includes that message. While nothing is
  captured yet, the hook first says "PROJECT MEMORY CAPTURE NEEDED": capture all waiting input,
  then save a checkpoint that includes it (with the `checkpoint_request_id` sent after the
  capture, if one arrives).
- Work that grew past the checkpoint interval while nothing is captured yet: the hook says
  "PROJECT MEMORY CAPTURE NEEDED: this chat has unsaved work". Capture all waiting input
  (`memory_request_status`, then one `memory_request_capture` with all its
  `pending_event_ids`; a follow-up to the request already open takes `mode` `revise`, a message
  that changed nothing `mode` `no_request_change`), then save one compact checkpoint with `memory_checkpoint_task` and the `checkpoint_request_id` sent after
  the capture. It is asked at most twice until the next capture.
- Claude Code: a message sent while you work is recorded as its own message, like any other
  (Claude Code gives every message of a running turn the same prompt ID; it is the turn's ID,
  not the message's). Capture it with whatever else waits.
- STORAGE_BUSY replies carry `retry_action` `retry_same_operation_shortly`: send the same call
  again in a moment with the same `operation_id`; an automatic checkpoint you were asked for is
  asked for again by itself.

## The watcher (7.5.0)

Project Memory Setup watches Project Memory's own rules and tells the person when one breaks: plain rules on this
computer, no AI model, no network. It reads Setup's hook outcome records and two small files this engine writes in
`runtime/` (`watch-events.json`: refused calls and size events; `watch-facts.json`: what is open, written at the
end of a hook call). Counts, times, record IDs and closed codes only, never prompt text or memory content.

Nothing changes for the AI: the watcher never sends a message, changes a hook's answer, blocks a call or answers a
form. Its warnings show on the control panel's Watcher page, on Claude Code's status line and, for reds, as a desktop
notification. When a read ran out of room it may raise one of two limits by itself (the catch-up size and the
recovery must-have floor), one step at a time, at most two a day, never past their maximum, with Undo in the panel.
Follow the refusal's own next step as always; the limit is raised for the next read.

## Setup's own files, moves and linked files (7.6.0)

Setup's files (its state file, its backups, the watcher's folder) and `project_memory/` are changed only by Project
Memory Setup or this engine. To move a project, set one up, forget one whose folder is gone, or clear copies a move
set aside, use Setup: its Move tab, its project list, the Families window and What's left. Never edit Setup's state file or copy a memory folder by hand;
a copied memory is refused (`SCOPE_MISMATCH`, `memory_copied`) until it is moved in.

After a project folder moves, a chat that still runs at the old place is told once that the project moved, with the
new place, and nothing more is saved from it. Start a new chat at the new place.

Attaching files from `project_memory/` to a Claude Cowork chat makes the Claude app keep them as hard links (two
names for one file). An update refuses to replace such a file; Setup names it and offers to make separate copies.
Attach an export or a copy instead.
