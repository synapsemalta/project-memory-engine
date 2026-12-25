# Project Memory 6.5.8 release candidate

Adapter updates and rollbacks use the offline code-only front door described in
`references/ADAPTER-REPAIR-6.7.1.md`. Each activation receives a new fingerprint
generation and requires capability re-verification. This does not upgrade a live
project automatically or supply host trust.

This candidate is undergoing S9 validation. Implementation through S8 has been
reviewed; the complete platform and native-host matrix remains unfinished.
Live installation requires the user's explicit authorization and the documented
backup and preservation procedure. Read references/API-6.7.1.md first;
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
  Call it before any other memory read; health, status and package reads share
  the same recovery allowance.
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
  (`consolidation: deferred` unless you consolidate first) -> `jobs_run` for the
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

Saves (commit_memory, checkpoint promotion, checkpoints, request and consolidation
controls) default to the full 65,536-byte response bound; reads keep 16,000 bytes.
If a save still reports `CONTEXT_INCOMPLETE` for its response size, no source was
saved: retry the identical request with the same `operation_id` and a larger
`budget.max_bytes` (the budget is not part of the operation's identity). Do not
run `consolidation_repair` for that refusal; repair marks the batch stale, after
which replanning needs a fresh anchor checkpoint. An unknown request field is
refused by name (`details.fields`); remove it and retry.

## Saving from Cowork (standing grant)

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
If required context still exceeds the selected byte/token budget, preparation
returns CONTEXT_INCOMPLETE without registering a context. Increasing a ceiling
cannot guarantee every future context will fit. Do not truncate mandatory rules
or claim a partial baseline is ready. Retrieve additional optional records on
demand through existing bounded expand_records/search_memory operations. Loading
every page still consumes total context; pagination is not unlimited capacity.

A control-panel slider or numeric setting for this is not part of this release. Any
such setting must explain these units, scope and trade-offs and offer Reset.

## Recall, recovery and preservation

Ordinary recall uses memory_search_saved / API-2 search_memory. It remains read-only,
requires no task/context/form, and leaves pending notices intact. Do not call
prepare_context for a read-only request or for semantic-search verification.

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

Automatic host notices and counters are distinct from agent-initiated writes.
If memory recovery is unavailable, continue independently clear, user-authorized
work under host policy and report the affected memory operation honestly.
Consult the delivery report for isolated, hosted-OS and native desktop evidence.
Neither synthetic metadata nor a passing fixture is a native desktop pass.

## Copy-ready requests for the save cycle (6.5.8)

These are the exact shapes a Codex or Cowork session uses, tested end to end.
Every request also carries `"api_version": 2`, a fresh `"request_id"` (UUID) and
the identity from discover and the capture notice: `project_id`, `store_epoch`,
`host_session_key` and `agent_id`. A call that changes something also needs a
fresh `operation_id` (UUID); reuse one only to retry the identical call. Values in
`<angle brackets>` come from the capture notice, the recovery card or an earlier
result. `active_request_ref` is always the latest one: each save, plan or
completion returns the new one (in `changed_requests` or `active_request_ref`).

1. `memory_request_status` (read the pending input):
   `{"task_run_id": "<run>", "context_generation": <gen>}`. The expected
   REQUEST_CAPTURE_PENDING reply carries `pending_event_ids`, `pending_set_sha256`,
   `input_revision` and `binding_revision` (in `data`, or `data.pending_input`
   during recovery).
2. `memory_request_capture`, a new request:
   `{"task_run_id": "<run>", "context_generation": <gen>, "operation_id": "<uuid>",
   "mode": "new", "expected_input_revision": <input_revision>,
   "expected_binding_revision": <binding_revision>, "pending_event_ids": ["<EVT-...>"],
   "pending_set_sha256": "<hash>", "capture_provenance": {"mode": "agent_interpretation",
   "source_ref": "codex:current-turn"}, "structured_request": {"request_format": 1,
   "active_request_id": "REQ-<new lowercase uuid>", "workflow_id": "<short-id>",
   "objective": "<what was asked>", "date_scope": null, "scope": {"task_id": "<task>",
   "worktree_id": "WT-main", "branch_ref": null}, "required_outputs": ["<output-id>"],
   "completion_conditions": [{"condition_id": "<condition-id>",
   "validator": "manifest_fields_equal", "output_id": "<output-id>",
   "expected": {"summary": "<text>"}}]}}`.
   To continue the same request after compaction use `"mode": "no_request_change",
   "classify_subset": true, "reason": "<why>"` and no `structured_request`.
3. `memory_prepare_context`:
   `{"task_run_id", "context_generation", "active_request_ref": {"id": "REQ-...",
   "intent_revision": 1, "record_version": 1, "binding_revision": 1,
   "input_revision": 1}, "input_mode": "current_request", "query": "<topic>",
   "intent": "implementation", "max_records": 8, "budget": {"max_bytes": 65536}}`.
   Keep `data.context_id`.
4. `memory_checkpoint_task`:
   `{"task_run_id", "context_generation", "operation_id", "active_request_ref",
   "payload": {"payload_version": 3, "project_id", "task_run_id",
   "context_generation", "active_request_ref", "scope": {"project_id": "<project>",
   "level": "task", "task_id": "<task>", "worktree_id": "WT-main", "branch_ref": null,
   "observed_commit": null, "path_prefixes": [], "topic_keys": []}, "objective",
   "current_subtask", "exact_next_action", "last_completed", "working_files": [],
   "evidence": [], "user_constraints": [], "provisional_hypotheses": [],
   "open_questions": [], "active_task_ids": [], "relevant_decision_ids": [],
   "source_refs": []}}`. The scope is the task's exact scope: if it is refused,
   `error.details.expected_scope` has it.
5. `memory_request_plan_action`:
   `{"task_run_id", "context_generation", "operation_id", "active_request_ref",
   "action": {"action_id": "ACT-<uuid>", "action_type": "source_operation",
   "output_refs": ["<output-id>"], "condition_refs": ["<condition-id>"],
   "original_operation_id": "<uuid for the save>", "external_key": null,
   "may_external_effect": false, "expected": {"workflow_id": "<same>",
   "date_scope": null, "scope": <the request scope>, "outputs": {"<output-id>":
   {"summary": "<text>"}}}}, "action_sha256": "<hash>"}`. `action_sha256` is the
   SHA-256 hex of the action as compact JSON with sorted keys, not ASCII-escaped:
   `json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
6. `memory_commit` (the save itself):
   `{"task_run_id", "context_generation", "operation_id": "<the action's
   original_operation_id>", "context_id": "<from prepare>", "action_id": "ACT-...",
   "expected_observation_revision": 0, "active_request_ref", "mutations": [{"action":
   "create", "kind": "task", "id": "<RECORD-ID>", "expected_version": 0, "content":
   {"summary": "<text>"}}], "output_records": {"<output-id>": [{"kind": "task",
   "id": "<RECORD-ID>"}]}, "wait_for": "follow_up"}`.
7. `memory_request_complete`:
   `{"task_run_id", "context_generation", "operation_id": "<new>", "context_id",
   "active_request_ref": <the latest, after the save>, "consolidation": "deferred"}`.
   It returns `completion_pending` and a `receipt_id`.
8. `memory_call` `jobs_run`:
   `{"task_run_id", "context_generation", "operation_id": "<new>", "receipt_id":
   "<from request_complete>", "max_jobs": 20, "deadline_ms": 30000}`.
9. `memory_resume_task`: `{"task_run_id", "context_generation",
   "budget": {"max_bytes": 65536}}`. It reports `completion_state: "completed"`.

A Cowork chat first opens its own task: `memory_request_notice` with
`{"notice": {"event_id": "EVT-<uuid>", "observation": {}}}`, then `memory_task_open`
with `{"operation_id", "task_id": "<TASK-ID>", "worktree_id": "WT-main",
"context_generation": 0, "expected_worktree_sha256": "<registered_worktrees
observation_sha256 from discover>", "identity_binding": {"mode": "host_explicit",
"host": "cowork", "source_ref": "cowork:connector-chat"}, "scope": <the task scope as
in step 4>}`, then `memory_call` `notice_bind` with `{"operation_id", "event_id",
"expected_envelope_sha256": "<from the notice result>", "task_run_id", "confirmed":
true}` (an explicit notice-to-task link, not a human confirmation). Its
host_session_key starts with `cowork:`.
