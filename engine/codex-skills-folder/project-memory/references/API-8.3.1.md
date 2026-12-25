# Project Memory 8.3.1 release candidate

Adapter updates and rollbacks use the offline code-only front door described in
`references/ADAPTER-REPAIR-8.3.1.md`. Each activation receives a new fingerprint
generation and requires capability re-verification. This does not upgrade a live
project automatically or supply host trust.

This candidate is undergoing S9 validation. Implementation through S8 has been
reviewed; the complete platform and native-host matrix remains unfinished.
Live installation requires the user's explicit authorization and the documented
backup and preservation procedure. Read references/API-8.3.1.md first;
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
`prepare_context` uses the normal caller budget and finishes recovery. From 7.8.0 the end
also closes an episode whose selected request is complete or paused (send that request's
exact current reference), or a task with no selected request (`"active_request_ref": null`);
the reply's `request_lifecycle` and `next_step` say what comes next. An end naming another
request or an older revision is refused `STALE_REQUEST` with the reference to use in
`error.details.current_active_request_ref` (`retry_action:
recovery_end_again_with_current_active_request_ref`).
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

A completed request can reopen. A later message classified `no_request_change`
keeps a finished request finished (since 6.6.7: its completion holds for the later
input and binding revisions). A `revise` or `replace` capture, or an explicit
`memory_request_select` of it, reopens or supersedes it (`lifecycle: active` again;
the original receipts stay). When nothing more is needed, complete the request
again: `memory_request_complete` with a new `operation_id`, then its jobs.

Saves (commit_memory, checkpoint promotion, checkpoints, request and consolidation
controls) default to the full 65,536-byte response bound; reads keep 16,000 bytes
(a search that sends no budget: 28,000, see "What changed in 8.0.0").
From 6.7.4 a read is not refused because its must-haves (the always-applies rules and the
current request) do not fit the budget sent: up to 262,144 bytes for `memory_prepare_context`
and `memory_resume_task`, and 65,536 for `memory_request_status`, they come in full anyway and
`data.budget_note` says so (`requested_max_bytes`, `granted_max_bytes`, `suggested_max_bytes`
and a one-line `message`); optional extras only use room within the budget sent. Past that
ceiling a preparation is refused `CONTEXT_INCOMPLETE` with `minimum_required_bytes` and
`error.details.retry_with` (6.7.3): send the same call again with that budget. Guarded reads
during an open recovery keep the recovery allowance's limits. A project with much
always-included knowledge can need more than 65,536 bytes.
If a save still reports `CONTEXT_INCOMPLETE` for its response size, no source was
saved: retry the identical request with the same `operation_id` and a larger
`budget.max_bytes` (the budget is not part of the operation's identity). Do not
run `consolidation_repair` for that refusal; repair marks the batch stale, after
which replanning needs a fresh anchor checkpoint.

From 6.6.2 a search (memory_search_saved / search_memory) that does not fit its
budget drops its lowest-ranked optional results until it fits and reports
`relevant_omitted_for_size` (also `retrieval.omitted_for_size`); the
always-included knowledge (`required`) is never cut. From 6.7.1, when the always-included
knowledge is more than any search can hold in full (over 65,536 bytes), the search
still answers: `required` lists every item (none left out), those not given in full
as index lines (`"indexed": true`: kind, id, version, status, authority, the start of
the summary and `expansion_ref`), and those named in `exact_refs` or matching the
query in full as the budget allows; `data.required_view` says how many (`mode:
"index"`, `items`, `in_full`, `by_summary`, `summary_chars`, `full_bytes`). To read an
indexed item, search again with `exact_refs` [{"kind", "id"}], a few at a time. Every
item still applies in full: prepare_context always returns them all in full (raise
its budget, up to 262,144 bytes). From 6.7.3 the same index is used when the
always-included knowledge fits but would push out the search's own results
(`required_view.reason: "room_for_results"`), and from 6.7.4 when it does not fit the
search's budget in full (`reason: "budget"`), with the longest summaries that fit; the
results get the room left. When even the list of IDs does not fit, that list comes past
the budget with no results (`reason: "past_budget"`) and `data.budget_note` names the
budget to send next time. Only knowledge too large even as a list of IDs (over the
65,536-byte maximum) is refused, with `report_oversized_required_knowledge`.
An unknown request field is refused by name (`details.fields`); remove it and retry.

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

Saving several decisions or rules at once (6.7.1): every record a commit saves must be
listed under one of the request's outputs, and each output's expected summary must equal
the summary of the record saved for it. So declare one output per decision or rule when
you capture the request (or `revise` it with the next message), with that record's exact
summary as the expected value; a single "decisions saved" output cannot hold them.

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

## Saving from Claude Code (standing grant)

From 6.6.2 a separate per-project grant, "Claude Code may save without asking"
(Project Memory Setup, Claude Code saving), covers Claude Code chats
(host_session_key `claude-code:...`). The project's memory server rereads Setup's
private state file on every call and, while the switch is on, registers the grant
for that call: `memory_discover` reports `claude_code_standing_grant`; a chat that
captures its pending input and prepares with `input_mode: current_request`
receives `input_basis: standing_project_grant`, `current_request_bound: true`,
`current_input_confirmed: false`, `capture_coverage:
claude_code_standing_grant`; receipts record `input_basis.coverage:
claude_code_standing_grant` and the grant. Completion verification works as for
Cowork. Each grant covers only its own host's chats. With the switch off, a
current-request preparation is refused with CURRENT_REQUEST_CAPTURE_REQUIRED and
`data.claude_code_saving: {"active": false, "reason", "how_to_turn_on"}`;
`memory_discover` carries the same object. Reasons: `switch_off`,
`project_not_set_up_for_claude_code`, `project_not_set_up_in_setup`,
`setup_state_missing`, `setup_state_unreadable`,
`setup_not_supported_on_this_system`. Turning it off refuses the next save
(`REBASE_REQUIRED`). The grant never approves accepting or changing operative
knowledge.

Start Claude Code in the project's top folder (the one holding `project_memory/`).
From 6.6.3 every hook of a session goes to the project its session started in
(`CLAUDE_PROJECT_DIR`), wherever its shell moves later, so one `cd` into a
subfolder no longer silences capture, compaction or recovery. A session started
somewhere else keeps the exact top-folder rule: its hooks reach a project only
while the shell is in that project's top folder.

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
and `budget`). A search takes no task_run_id or context_generation: sending them is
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
   "classify_subset": true, "reason": "<why>"` and no `structured_request`. Add
   `"task_fence"` while this task holds a lease (a `no_request_change`
   classification needs none).
3. `memory_prepare_context`:
   `{"task_run_id", "context_generation", "active_request_ref": {"id": "REQ-...",
   "intent_revision": 1, "record_version": 1, "binding_revision": 1,
   "input_revision": 1}, "input_mode": "current_request", "query": "<topic>",
   "intent": "implementation", "max_records": 8, "budget": {"max_bytes": 131072}}`.
   Keep `data.context_id`. A long request (many actions and outputs) or a project with much
   always-included knowledge can outgrow that budget: from 6.7.4 the context still comes, and
   `data.budget_note` names the budget to send next time. Past 262,144 bytes `CONTEXT_INCOMPLETE`
   carries `error.details.retry_with`; send the same call again with that budget (6.7.2, 6.7.3).
   Past the largest budget it says to complete the request and start a new one.
4. `memory_checkpoint_task` (8.0.0: one call; no prepare needed):
   `{"task_run_id", "context_generation", "operation_id", "payload":
   {"payload_version": 3, "objective", "current_subtask", "exact_next_action",
   "last_completed", "working_files": [], "evidence": [], "user_constraints": [],
   "open_questions": []}}`. Leave out the lists you have nothing for. The engine fills
   in the project, the task run, the generation, the request reference of this chat's
   selected active request, the task's scope and the empty lists, then checks the whole
   payload as before; the stored checkpoint is the same as the long form's. Add
   `"checkpoint_request_id"` and its `operation_id` when a CHECKPOINT REQUEST named
   them, and `"waiting_input": {"mode": "no_request_change", "reason": "<why>"}` when
   messages wait that change nothing: the call files them first (the receipt's
   `waiting_input_filed` counts them); without it, input that waits still refuses the
   save with `REQUEST_CAPTURE_PENDING`, and a message that changes the request is
   captured with `memory_request_capture` first. Paths in `working_files` and elsewhere
   are relative to the project folder (`src/app.py`, never `/Users/...` or `C:\...`); a
   refusal for an absolute path is fixed by correcting the paths and sending the same
   call again with the same `operation_id` (6.7.1). The long form of earlier releases
   still works: `{"task_run_id", "context_generation", "operation_id",
   "active_request_ref", "payload": {"payload_version": 3, "project_id", "task_run_id",
   "context_generation", "active_request_ref", "scope": <the task's exact scope>,
   "objective", "current_subtask", "exact_next_action", "last_completed", every list,
   "source_refs": []}}`; a scope that is refused comes back in
   `error.details.expected_scope`. `source_refs` lists saved records the checkpoint
   relies on as `{"kind", "id", "version"}` objects (usually `[]`), never text.
5. `memory_request_plan_action`:
   `{"task_run_id", "context_generation", "operation_id", "active_request_ref",
   "action": {"action_id": "ACT-<uuid>", "action_type": "source_operation",
   "output_refs": ["<output-id>"], "condition_refs": ["<condition-id>"],
   "original_operation_id": "<uuid for the save>", "external_key": null,
   "may_external_effect": false, "expected": {"workflow_id": "<same>",
   "date_scope": null, "scope": <the request scope>, "outputs": {"<output-id>":
   {"summary": "<text>"}}}}}`. Leave `action_sha256` out and the engine computes it
   (6.6.6). If you send it, it must be the SHA-256 hex of the action as compact JSON
   with sorted keys, not ASCII-escaped:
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
   It returns `completion_pending` and a `receipt_id`. This ends the request; a chat never
   calls `task_close` (6.7.1): tasks stay open between requests, and `task_close` is refused
   for a request that is already complete. It first finishes this task's
   waiting follow-up jobs (INDEX, continuity, search vectors; up to 20 s) and
   afterwards its own, so a save made with little time left no longer blocks it.
8. `memory_call` `jobs_run`:
   `{"task_run_id", "context_generation", "operation_id": "<new>", "receipt_id":
   "<from request_complete>", "max_jobs": 20, "deadline_ms": 30000}`, only when step 9
   still reports `completion_pending`. `stop_reason: embedding_model_loading` means the
   search model has started loading: run it again in a few seconds.
   `embedding_slot_busy` names the job holding the embedding slot and when its claim
   ends (`data.embedding_wait`).
9. `memory_resume_task`: `{"task_run_id", "context_generation",
   "budget": {"max_bytes": 65536}}` (never `task_fence`). It reports
   `completion_state: "completed"`. A later message classified `no_request_change`
   keeps it completed; a `revise` reopens it (`lifecycle: active`): when done,
   complete it again (steps 7 and 8, new `operation_id`).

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

In a chat without hooks (Cowork, or the connector used from another app) every new message is
recorded with `memory_request_notice`, linked with `notice_bind` and captured or classified
before the next save (6.7.1). The Cowork connector's `memory_note_message` does all four in one
call: `{"host_session_key", "task_run_id", "context_generation", "no_change": true|false,
"reason"}`. With `no_change` true (and a reason) it files the message as no change; with false it
records and links it and returns the `pending_event_ids`, `pending_set_sha256` and revisions its
capture needs. A fresh `event_id` per message is optional; the same call sent again replays
instead of recording the message twice. Done by hand, send `notice_bind` only after the notice
has returned its `envelope_sha256`: a bind sent earlier is refused (`INPUT_IDENTITY_CONFLICT`)
and saves nothing.
In a busy task `memory_request_status` answers in full past its default budget, up to 65,536 bytes,
with `data.budget_note` (6.7.4); only past that may it answer `CONTEXT_INCOMPLETE`, and that answer
still names `pending_event_ids`, `pending_set_sha256`, `input_revision` and `binding_revision`,
which is all a `no_request_change` capture needs. A `revise` sends the whole
structured request with every output kept: pass `"budget": {"max_bytes": 65536}` to
`memory_request_status` to see it. After a call that saves, the Cowork connector itself runs the
project's background chores when they are due (6.7.1), and after a successful read too where
Cowork may save without asking (6.7.2); there is nothing to call for that.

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

## What changed in 6.6.0

- Saves report blanked secrets: `data.redactions` and a `CONTENT_REDACTED` warning.
  Card and IBAN numbers are blanked only when their check digits are valid.
- After a call that saves to the main store, a few of this task's due INDEX and
  continuity jobs run automatically (never after reads, replays or inside hooks).
  `jobs_run` still drains the rest.
- A PROJECT MEMORY CHECKPOINT REQUEST can arrive while new input is pending: capture
  or classify the input first, then save with the `active_request_ref` the capture
  returns.
- Completing a request with unsorted checkpoint notes asks for one bounded
  consolidation pass and `consolidation: done`; use `deferred` only when a pass is
  not possible. Notes unsorted for 7 days are parked and stop blocking completion.
- Codex helper chats with no chat log get no notice and no task. Untouched automatic
  task shells idle for 24 hours are closed; a returning chat gets a fresh shell.
- A recovery with no recovery read for 2 hours stops pausing checkpoint requests
  (it is not marked recovered). While a recovery is open, health and status reads
  are capped at 4 KB.
- `search_memory` can add `provisional_notes` (unsorted checkpoint notes) and
  `past_requests` (earlier request summaries). Both are labelled leads, never
  authority or current instructions. Request summaries (only the summary) are
  embedded for meaning-based matching.

## What changed in 6.6.3

- A Claude Code session's hooks stay with its project. Its hook `cwd` follows every
  `cd`; `CLAUDE_PROJECT_DIR` stays at the folder the session started in. When that
  folder is a registered worktree root, every hook routes by it, so a `cd` no longer
  silences the hooks (live test 12) and a chat never splits across projects. Other
  hosts, and sessions that started elsewhere, keep the exact top-folder rule.
- Completion proves that the save reached INDEX (the published INDEX includes the
  save's revision) instead of demanding that nothing changed since. Another chat
  opening a task no longer blocks `request_complete` with
  `COMPLETION_EVIDENCE_INCOMPLETE`, or turns a completed request back into
  `completion_revalidation_required`.
- `FENCE_EXPIRED` names its cause (`details.cause`), the fence and the next call
  (`retry_action`); `consolidation_end` reports the `task_fence` that later saves
  carry. See "Tidy-up pass, step by step".

## What changed in 6.6.4

- Housekeeping after a save also marks INDEX jobs (`projection_refresh`) of any chat
  done once they have waited 10 minutes and the published INDEX already includes
  their revision: their one effect exists, so nothing is rendered or run. Claimed
  jobs, continuity deliveries and embeddings are never touched. The caller's
  maintenance receipt lists the jobs; each job's result says
  `covered_by_published_index` and `retired_by_receipt`.
- `memory_health_status` with a task reports `housekeeping.this_chat_waiting` and
  `other_chats_waiting` beside the total. Waiting jobs never block saving or
  completion; each chat's jobs run after that chat's next save.
- A recovery card with no usable saved next action now says "No saved next action
  (request complete or changed)" instead of "CARD INCOMPLETE".
- Rules: captures and classifications carry `task_fence` while a lease is live,
  reads never do; a `no_request_change` classification reopens a completed
  request (complete it again); start Claude Code in the project's top folder; a
  Cowork read names its chat (`cowork:<chat id>`, agent `root`).
- The Cowork connector (Setup 6.6.4) fills in an omitted `api_version` (2) and
  transport `request_id` for discover, status, health and search.

## What changed in 6.6.5

- On Windows Setup writes each hook and the Claude Code status line as
  `powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand <base64>` (an
  encoded literal argument vector). Integration observation now decodes exactly that
  form and judges the words inside it, so Project Memory's own hooks and status line
  are recognized on Windows (before, the status line read as absent). Any other
  command, including any other PowerShell command, stays opaque. The pinned
  descriptor check is unchanged.
- Windows status-line collector: the private launcher has 5 seconds (was 1) to report
  ready. Nothing runs before its gate token, so waiting longer never runs or repeats
  anything; a refusal names the error class.
- Setup 6.6.5 records installed file names with `/` on every system (on Windows a
  second Setup run, the Codex hook review and the status-line setup refused).

## What changed in 6.6.6

- Search model requests (embeddings) all name the same runner options (a 4,096-token
  context) and ask Ollama to keep the model loaded for 30 minutes after its last use
  (was 5). Without a pinned context Ollama sized it from the computer's memory
  (32,768 tokens from 24 GB: about 5.8 GB for the default model; with the pinned
  context it held about 2.4 GB on an Apple Silicon Mac, measured on 19 October 2026).
  Stored vectors stay current: neither value is part of their fingerprint.
- An embedding job is claimed only when the call has time for it. While Ollama
  reports the model unloaded, a job needs about 8 s (or 1.5 times the cold load this
  process measured, plus 1 s); otherwise it stays queued, unclaimed and with its
  attempts unchanged, and a background load starts (no text is sent). A loaded model
  needs three times its observed call time. Before, a short call (1 s of
  housekeeping, a 5 s save) lost every cold load, and Ollama aborts a load when its
  caller gives up.
- An embedding claim lasts at most 30 s beyond its worker's budget (was 120 s
  whatever the budget), so a call that could not release its claim no longer blocks
  every other embedding for two minutes.
- `jobs_run` says why embeddings wait: `stop_reason` `embedding_slot_busy` (the job
  holding the slot and when its claim ends, in `data.embedding_wait`) or
  `embedding_model_loading` (the time needed and whether a background load
  started), instead of `no_due_job`.
- `memory_request_complete` first runs this task's due follow-up jobs (every save of
  the task, or the receipts in `source_receipt_ids`) in a separate worker for up to
  `continuity.completion_follow_up_seconds` (default 20; 0 = off), waiting briefly
  for a retry time, a busy slot or a loading model. After a saved completion it runs
  the completion's own INDEX and continuity jobs (up to 10 s). Its checks and its
  answer are unchanged.
- `memory_request_plan_action` computes `action_sha256` when it is left out.
- Search: provisional notes match words whatever their endings, and when nothing
  matches the most recent notes come back, labelled `matching: "recent_unmatched"`.
- Health: `automatic_checkpointing_note` explains each state in one sentence
  ("unverified" while hooks are seen working is not a failure). A host that sends no
  chat identity with its calls (Claude Code, Cowork) gets a `note` in the native
  identity diagnostic saying that this is expected.
- Helper programs (git, the Codex version check, the legacy hook helper) run with an
  empty stdin and no console window on every system; on Windows a timeout stops the
  whole helper tree (6.6.5 Windows build 3, now in both packages).

## What changed in 6.6.7

- Search by meaning finds every saved note. Records carried over from an older store when
  a project was upgraded kept their keyword entries but never got search vectors (in one
  real project 1,222 of 1,350 notes). Project Memory Setup now gives every note a vector
  from the project's model when it installs or updates a project (newest first; it can stop
  and continues next time), and `health_status` says how many notes search by meaning can
  find (`report.search.notes_with_vector`).
- Search model picker in Setup: Qwen3 Embedding 0.6B (default), 4B and 8B, exact tags only.
  Setup shows what each finds (benchmark retrieval scores) and costs on this computer (download,
  memory while loaded, measured search time). A switch prepares every note for the new model
  first; the project's `embeddings.model` changes only when all are ready (the earlier
  `config.yaml` is kept in `project_memory/upgrade-audits/`). Each model keeps its vectors,
  so switching back is quick. Change the model in Setup, not by editing `config.yaml`.
- `embeddings.vector_min_cos` defaults per model (0.45 for each offered model; measured with
  the question instruction on, a lower cut-off ranked worse); after a switch Setup writes one
  calibrated on the project's own notes against the 0.6B model's 0.45, marked
  `# set by Project Memory Setup`. A cut-off the person set is kept.
- `embeddings.query_instruction` (`auto`, `on`, `off`): whether search questions get the
  Qwen3 retrieval instruction. Notes are embedded without it either way, so it needs no new
  vectors. `auto` (the default) is on for the offered Qwen3 models: on a copy of a real
  project (1,356 notes, 104 questions) the whole search put more of the right notes in the top
  five (0.6B 61% to 63%, 4B 63% to 66%), and at the same cut-off far fewer unrelated notes got
  through.
- Measured on a 16 GB Apple Silicon Mac: the 4B model holds 4.4 GB while loaded (0.6B 2.4 GB);
  a search takes 0.11 s (0.6B 0.02 s), the first one after the model was unloaded 2.8 s (0.9 s),
  and preparing 1,356 notes 11 minutes (2 minutes).
- `embeddings.keep_alive` (optional, for example `15m`): how long the search model stays
  loaded after its last use. Without it, the share of this computer's memory the model takes
  decides: up to 15% 30 minutes, up to 25% 15 minutes, more 5 minutes. The next search after
  that waits a few seconds while the model loads.
- A model counts as installed only by its exact tag (`qwen3-embedding:4b` is not
  `qwen3-embedding:0.6b`).
- `health_status` adds `report`: a few plain lines and the same facts as fields (hooks working
  or not running here with the fix; saving per app; waiting background jobs by whose they are,
  none of which blocks saving; the search model, loaded or asleep, and how many notes it can
  find). Counts, states and times only. A stored "unknown" no longer stands beside a live
  "verified in use" for the same connection.
- Codex prompts that arrive with no chat-log path are Codex's helper chats: no automatic task
  is created for them (`continuity.automatic_binding_requires_transcript`, default true). A
  named log not written yet still binds.
- A message classified as changing nothing no longer reopens a finished request, and a
  finished request's own continuity delivery is not made obsolete by a later message before
  it ran.
- Housekeeping after saves also closes runs a chat opened itself and left, never bound to a
  request and idle for `continuity.manual_run_idle_days` (default 14; 0 = off), and marks
  deliveries that only such runs could apply as not needed, each with a receipt; nothing is
  deleted. On a slow computer housekeeping gets as long as the saving call itself took, up to
  4 seconds.
- `maintenance` action `close_abandoned_request` (above).
- IDs shaped like an IBAN bank number (such as `TASK-PM666-STATUS-20261019`) are refused only
  when their check digits are valid; a run of 13 or more digits in an ID or a path is still
  refused. Every refusal names the field and what is allowed.
- A search whose model is still loading gives the question embedding at most half the time
  left and answers by keywords, saying so, instead of running out of time. Since 6.7.2
  `retrieval.reason` says why search by meaning was unavailable (`search_model_slow`,
  `search_model_unreachable`, `search_model_mismatch` or `search_model_error`) and
  `retrieval.no_saved_records` is true while the project has no saved records yet.
- Codex's project connection is named `project-memory` (was `project-memory-621`); its tools
  stay approved. Claude Code kept its earlier name in 6.6.7 so it would not ask again (6.6.8 renames it too and carries the approvals over).
- When Project Memory's hooks stand down in a project (older project-level hooks are in the
  way), the hook message and health say so and name the fix: Project Memory Setup, Install /
  update (for Codex, then Allow Project Memory), which backs them up and replaces them.

## What changed in 6.7.0 (new since 6.6.7)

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
  `select_new`: true makes the new request the selected one, false keeps the current one
  selected) when it moves to other work; `no_request_change` (with a `reason`) when it changes
  nothing. While a request is open, `mode` `new` is refused REQUEST_CLARIFICATION_REQUIRED with
  `error.details.open_requests` (each one's `active_request_ref`, `workflow_id`, `lifecycle`,
  `selected`) and `details.how`, the same guidance per mode; an unknown `mode` or a missing
  `select_new` names the field and the modes (6.7.3). `memory_request_status` takes
  `project_id`, `store_epoch`, `task_run_id`, `context_generation`, `host_session_key` and
  `agent_id` (no `worktree_id`); when its reply does not fit the budget it names one that does
  in `error.details.retry_with` (6.7.3), or say which request with `active_request_id`; from
  7.7.0 a request list past 65,536 bytes comes cut short (`has_more`) instead.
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
  `pending_event_ids`; a follow-up to the request already open takes `mode` `revise`, a separate
  new piece of work a new request (`mode` `additional`), a message that changed nothing `mode`
  `no_request_change`), then save one compact checkpoint with `memory_checkpoint_task` and the `checkpoint_request_id` sent after
  the capture. It is asked at most twice until the next capture.
- Claude Code: a message sent while you work is recorded as its own message, like any other
  (Claude Code gives every message of a running turn the same prompt ID; it is the turn's ID,
  not the message's). Capture it with whatever else waits.
- STORAGE_BUSY replies carry `retry_action` `retry_same_operation_shortly`: send the same call
  again in a moment with the same `operation_id`; an automatic checkpoint you were asked for is
  asked for again by itself.
- Background chores: waiting INDEX updates, other chats' continuity updates and search vectors
  of quiet chats run by themselves in a short low-priority background run (counts in
  `health_status` `report.jobs`); you never need `memory_jobs_run` for other chats' work. Settings:
  `continuity.background_chores_enabled`, `continuity.background_interval_seconds`,
  `continuity.housekeeping_sweep_minutes`.
- A search model switch Project Memory Setup could not finish is finished by those chores while
  the project is in use; the project keeps its model until every note is ready
  (`health_status` `report.search` says how far it is). Change the model in Setup, never by
  editing `config.yaml`. From 6.7.1 these steps size their requests to how fast the search
  model answers on this computer (a plan's `last_state` `too_slow` means a request ran out of
  time, not that the model is missing), set aside a note too long for a background step
  (`needs_setup`: Finish now in Setup prepares it) and also run after a housekeeping run that
  ran out of time.
- Codex session starts of kind `clear` and `fork` are ordinary session starts.
- Claude Code's project connection is named `project-memory` too (it was `project-memory-621`);
  Project Memory Setup gives the person's approvals for the old name to the new one.

## What changed in 8.3.1

No call, reply or stored format changed. Project Memory is open source from this release on: the package holds LICENSE (the
Apache License, Version 2.0) and NOTICE, and the plugin manifests and the packages' metadata name that licence.

## What changed in 8.3.0

No stored format changed, and no call that worked before is refused now.

- `memory_search_saved` (and `memory_family_search`, `memory_project_search`) take `also`: the same question in one or two
  other wordings (a text or a list, at most 2 are used, 2,000 characters each). The question's own first results keep their
  places and the best of the other wordings come in below them, in every tier. Send it with every search: a note that says
  the same in quite different words is found a third more often.
- Checkpoint history is ranked anew. A text counts more when it has the question's rarer words, a text the search model has
  not read yet is no longer pushed behind all others, and a passage that suits every question stands back.
  `continuity.search_history_max_items` is 14 now (it was 6), in the same room: the reply is cut to its budget as before.
- A task lease goes on by itself. It still lasts 30 minutes from its last use, but when that time is up it stays this
  run's until another run claims the task: the next save with the same `task_fence` goes through and the lease lasts again.
  A refusal `FENCE_EXPIRED` now means that somebody else came between; it says what to do.
- `remember`: a request that asked for nothing but that fact is completed right after it, with `"consolidation": "done"`.
  The checkpoint's lines that only say the fact again, in the same words, and in such a request the line on what was done,
  need no sorting pass (they stay in the checkpoint and are found there). `data.remembered.next` says which value to send.
- Notes of earlier chats are sorted in one call: `memory_consolidation_disposition` with `"source": "history"` and `groups`, up
  to 20 of `{"group", "disposition"}` (at most 10 of them `promote` or `propose`). The engine writes the checkpoint with their
  texts, opens the pass, decides and closes it, each step through the public call. It needs the chat's own task lease and one
  `memory_prepare_context` before the first such call. The reply has the counts, the records, `next_groups` (`limit`, up to
  20), the `active_request_ref` for the next call and the time of day. `memory_consolidation_queue` with `"source":
  "history"` takes a `limit` up to 20, says how to answer (`decide_with`) and names beside each note the saved memories
  closest to it in meaning (`saved_already`).
- A `memory_checkpoint_task` that names the current `active_request_ref` may carry `waiting_input` too. Until 8.2.0 it filed
  the messages and was then refused as `STALE_REQUEST`, because its own filing had moved the reference on.
- With a message of the person the prompt hook may add a note that starts `PROJECT MEMORY RULE?`: a sentence of it sounds
  like a standing instruction ("always ...", "from now on ..."), quoted. It is found by a list of words on this computer,
  never in pasted text or code. Whether it is meant for later work is for the agent to judge; if so it goes into `remember`
  as a `constraint` and waits for the person's OK. It follows `recall_on_message_enabled`.
- What an app hands to a chat by itself (the report of a helper agent, a finished background task) is no longer kept or
  shown as something the person said. In `chat_history` its `who` is `app`.
- A second search model: `embeddinggemma:300m-qat-q8_0` (768 numbers, questions with its own prefix, notes as they are). A
  model's profile can carry its own limits for "alike": a likeness of 0.8 means something else with every model.
- A daily backup of a project is one file, `<name> <date> [<id>].pmbackup`, made by `scripts/memory_v830_backup.py` in a
  folder the person chose in Setup: the parts of a move file under its own name and seal. Move in takes it; the memory that
  is there goes aside as `project_memory-before-restore-<time>`.
- The background report (`runtime/background/status.json`) also counts the proposals that wait, and `runtime/watch-facts.json`
  says since when deliveries to chats have waited, so that old finished work is not taken for work that is stuck.

## What changed in 8.2.0

- No stored format changed and no call changed its shape. The control panel is redesigned, and the watcher tells the person
  what is wrong, why, and what helps, in plain words.
- A fact saved with `remember` is found by its meaning right away: the background run that makes its search vector is due at
  once. Before, that could take up to ten minutes; by its words it was always found at once.
- The refusal for a missing `task_fence` says what to send: a new call, with a new `operation_id` and the `task_fence` it
  names. It used to say "Repeat this call", which was refused again: an `operation_id` belongs to one exact call.
- The watcher no longer takes a slip of one chat for a broken memory. A call that names the scope of its task wrongly
  (`SCOPE_MISMATCH` without one of the reasons for a copied or moved memory) is not reported as "memory cannot save", and a
  save that goes through ends that warning. For this, `runtime/watch-facts.json` also carries the reason of a refusal (closed
  values only), when each task last saved, and how much a chat has done since its last checkpoint: numbers, never a text.
- When several tool calls of a chat ended at the very moment its recovery was completed, one hook could answer with a
  database error (`UNIQUE constraint failed`). Nothing was lost by it; the event is now noted once.
- Where a person changes how their chats remember: in the control panel, Settings (one page for each project), or the
  Settings tab of the project itself.

## What changed in 8.1.0

- No stored format changed. The control panel is new, and the person can do more in it. Calls that worked keep working;
  two take one more field (`remember`, `waiting_only`).
- **What lasts, in the checkpoint call itself.** `memory_checkpoint_task` takes `"remember": [{"kind": "step", "summary":
  "<the fact>"}]`, 1 to 10 of them, with the fields a tidy-up's `promote` and `propose` take. The engine saves each fact as a
  record in that same call: a `step`, `task` or `artifact` as lasting memory, a `decision` or `constraint` as proposed for
  the person. It used to take a tidy-up pass, or a planned save of its own. See "Saving what lasts in one call (8.1.0)" in
  AGENTS-DETAILS.md.
- `memory_consolidation_queue` with `"waiting_only": true` lists only the notes that still wait, passing over the sorted
  ones. A pass holds up to 30 notes (it was 10), 10 a call, so a long chat's notes fit into fewer passes. When a pass is done
  and others still wait, completing with `consolidation: deferred` is right: they stay in the queue.
- **PROJECT MEMORY RECALL is stricter and shows the right place.** What is added to a message (at most 2,400 bytes; 2,000
  before) is judged and shown by its best few sentences, not by the start of a text; words of any request ("fix", "test",
  "open") make no match by themselves; a question about a fact is still answered when it is asked in plain words. A
  checkpoint saved a moment ago counts, and so does what this chat said before its last compaction. A line may name the
  words of the question that no match holds: the nearest match is then probably not the answer, so search.
- Search by meaning in a project with many checkpoints is about nine times faster, with the same best results.
- A request can be completed on a computer without a search model: search vectors that nothing can make here no longer hold
  it up. They are made later when a model is there.
- The control panel can bring a project's earlier chats into its chat copy, on the person's click (Chats tab). They come back
  in `chat_history` and in PROJECT MEMORY RECALL like any kept chat, with the date they were said. A chat or a message the
  person forgot stays forgotten: it is not brought in again.
- **Words in any language.** A search by words, PROJECT MEMORY RECALL and the kept chats find words in every language and
  alphabet, and a letter with one accent counts as the plain letter: "uberfahrt" finds "Überfahrt". A word used to be cut at
  every letter that is not plain English, so it was found by its meaning only, or not at all. Plain English is cut as before.
- What a chat app puts around a message as its own text (reminders, notices) is no longer kept as something the person said,
  and is not matched or shown.
- The person can now delete, put back, correct and finish any memory in the control panel, not only accept, decline
  or retire decisions and rules. Each click is one version of the record, saved by the engine under the person's own
  name: `provenance.review` says `method: "control_panel"` and which click it was (`accept`, `decline`, `delete`,
  `restore`, `edit`, `done`, `reopen`, `undo`).
- A memory the person deleted has the status `deleted`: no search, no PROJECT MEMORY RECALL, no prepare and no INDEX
  gives it any more. After 30 days, or at once with Erase, its words are blanked for good in every place the store
  keeps them; the ID, the dates and the receipts stay. Kept chats and checkpoint notes that say the same are not
  touched by that.
- What the person deleted or corrected is their decision: `remember` and a tidy-up pass do not save the same words again.
  Never save a deleted memory again, and never write the old
  words back, unless they ask for it. A commit that names a deleted record as its target is refused as before
  (`STALE_RECORD`): read the record first.
- A task the person marked as done has the status `done`. Do not reopen it.
- A click never holds up the chat that saved the memory. When the person corrects, finishes, deletes, answers or erases a
  memory after it was saved, the save keeps its proof: its evidence says `saved_source_changed_by_the_person_afterwards` and
  names the memory under `changed_by_the_person`. The request completes, and a tidy-up pass ends, as they are. Never save the
  memory again to get there. (In 7.0 to 8.0.5 an answer to a proposal kept the request of the save open.) What anything
  else changed is refused as before.

## What changed in 8.0.5

- No call and no stored format changed. 8.0.5 makes the project's own copy of its chats work: 8.0.0 to 8.0.4
  never wrote it. It also removes two echoes that a working copy would have brought.
- The copy is written. With the person's switch on, the prompt hook keeps the person's message and the stop hook
  keeps the AI's final reply in `project_memory/runtime/chat-copy.sqlite`, as 8.0.0 describes. In 8.0.0 to 8.0.4
  the step that checks where the memory lives was handed only three of the store's values, took every memory for
  a copy made elsewhere and kept nothing, without a word. The file appears with the first message after the
  update. What was said before the update is not in it.
- `chat_history` in a search and the `said in a chat` lines of PROJECT MEMORY RECALL therefore return something
  for the first time. Both are as 8.0.0 built them, except for the next three points.
- PROJECT MEMORY RECALL leaves out what the asking chat itself said: that chat still holds its own words. What a
  chat said stays in the copy, for other chats, other apps and a search.
- A search leaves out the message it is asked with: the newest message of the person in the asking chat (the
  `host_session_key` of the search) is not among `chat_history.items`. Everything else that chat said is a result
  like any other, and `chat_history.reach` still counts every kept line.
- A message is looked up before it is kept, so it is neither found nor counted in its own look-up.
- A memory that does not save here (moved out, or a copy that was never moved in) still keeps no chat.

## What changed in 8.0.4

- No call and no stored format changed. 8.0.4 corrects the check that `memory_request_complete` makes of the
  saves of a request.
- A request that saves the same record more than once can be completed. Until 8.0.3 completion asked of every
  save that its record was still at the exact version that save wrote. A request that saved a record and saved
  it again later (a status record that is updated as the work moves on, for example) was refused with
  `COMPLETION_EVIDENCE_INCOMPLETE` every time, and a read showed the earlier save as
  `known_commit_evidence_incomplete`. With search vectors on there was a second reason: every save replaces the
  record's vector, so the vector of the earlier save could not be found again.
- From 8.0.4 an earlier save counts as replaced when every later version of its record was written by a guarded
  save of this same request. In `evidence_reconciliation` and `source_reservation_observations` it then reads
  `status: verified` with `reason: saved_source_replaced_by_a_later_save_of_this_request`, an empty
  `verified_outputs`, and `replaced_records`: for each record its `kind`, its `id`, the `version` this save
  wrote and the `current_version`. Its search vector job reads `effect: replaced_by_a_later_save`. The latest
  save carries the proof of the output and is checked exactly as before.
- Nothing else is accepted. A record that another request or another chat changed still blocks completion, and
  so does a latest save whose follow-up work has not finished.
- A request that was left open by this refusal completes after the update: send `memory_request_complete` again
  with a new `operation_id`. Nothing has to be saved again.

## What changed in 8.0.3

- No call, reply or stored format changed. 8.0.3 corrects the project's memory server, the MCP server that Codex
  and Claude Code call.
- `memory_consolidation_disposition` with a `promote` or a `propose` now saves when it is called through that
  server. In 8.0.1 and 8.0.2 the server gave a current-request observer to `prepare_context`, `request_complete`
  and `resume_task` only. The save that a disposition call prepares for itself had none, so the call answered
  `CURRENT_REQUEST_CAPTURE_REQUIRED` ("stopped at the step prepare") although the chat's own
  `memory_prepare_context` had just succeeded. Nothing was saved and the notes went back to the queue. The other
  dispositions were not affected, and neither were calls through the Cowork connector or OpenClaw.
- A chat that met this refusal does nothing special after the update: its notes are still in the queue, and the
  next pass saves them.
- `"origins"` (the other notes of the pass that say the same thing) belongs to the note's item, beside `"promote"`
  or `"propose"`, never inside it. The written steps show it.

## What changed in 8.0.2

- No call, reply or stored format changed for a chat. 8.0.2 corrects the control panel's numbers and, on a Mac,
  what Setup does before it looks into a project.
- The control panel's data (`memory_v70_panel_data`, which the panel's own server reads, never a chat) carries
  `counts` in `summary()` and `detail()`: `records` (the memories in the store), `loaded` (how many of them the
  reply holds), `omitted` (the ones the load limit left out, by `kind` and `status`, each with `n`) and
  `omitted_before_ms` (none of those changed after that moment). `summary()`'s `memories` includes them. A request
  is not a memory and is not counted.

## What changed in 8.0.1

- `memory_consolidation_disposition` takes two more dispositions per note. `"promote"` with
  `"promote": {"kind": "step" | "task" | "artifact", "summary"}` saves the note as a lasting record.
  `"propose"` with `"propose": {"kind": "decision" | "constraint", "summary"}` saves it as a proposed
  decision or rule: it waits in the person's Review and applies only after they accept it. `"origins"`
  on either puts several notes that say the same into one record. The engine makes the calls of the
  guarded save route itself (anchor checkpoint, planned batch, action reservation, preparation, save,
  read-back), each with its usual checks and receipt. The reply names the records in `data.saved`,
  returns the request reference the save advanced to in `data.active_request_ref`, and lists
  proposals that have to wait in `data.waiting`. Sent again with the same `operation_id`, a call
  finishes what an interrupted one began and makes nothing twice. A call that saves may take up to
  30 seconds unless it names `deadline_ms`.
- The output `memory-tidy-up` is the pass's own: a request does not declare it. Only the planned
  batch of an open pass can reserve it, for new steps, tasks and artifacts and for decisions and
  rules as proposed. Every other output still has to be declared in the captured request.
- `memory_consolidation_end` returns `data.counts` (`promoted`, `proposed`, `kept`, `dropped`,
  `left`, `records`) and `data.summary` in words, and tries the read-back of the pass's saved
  records once more before it judges `done`.
- `memory_consolidation_queue` no longer lists the notes an anchor checkpoint only carries forward
  (they are copies); a search's unsorted notes leave them out too.
- A save that a pass reserved and never made (it was refused and undone) no longer keeps the
  request from completing.
- `review_proposals_max` (20; 1 to 200): how many proposed decisions and rules may wait for the
  person in one project. Past it a `propose` saves nothing and its note stays undecided.
- The hooks' tidy-up offer says in plain words what to save, propose and drop, with one call that
  can be copied. A checkpoint request for a message marked important also asks the chat to propose
  that message as a decision or rule when it is one.
- "Tidy-up pass, step by step" is rewritten around promoting, and "Consolidation: the long route"
  describes the calls the engine now makes itself.
- `memory_checkpoint_task` in the short form (the note alone as `payload`) now also saves when it
  names a `checkpoint_request_id`, which is the call a checkpoint request asks for. In 8.0.0 that
  call was refused with `IO_ERROR` (message `'active_request_ref'`) and saved nothing unless it also
  carried `active_request_ref`. The checkpoint request is linked to the reference the engine fills in.
- `memory_consolidation_queue` takes `"source": "history"`: the project's earlier notes that never
  became lasting memory, grouped when they say the same thing, constraints first, most-said first,
  with `data.notes_waiting` and `data.review` (`proposals_waiting`, `proposals_max`, `room`), and
  `"skip": N` to read further down. Read-only.
  A chat restates a group's text in its own checkpoint and saves it through a normal pass; the group
  leaves the list once a note with its text is saved or dropped. The background chores keep the list
  in `runtime/catch-up.sqlite` (derived, rebuilt when needed; no model is called for it).
- `memory_health_status` has a part `tidy_up`: what passes saved and proposed in the last seven days,
  how many proposals and how many earlier notes wait, and `nothing_learned` when passes sorted 30
  notes or more in those days and saved none. The chores' report carries the same numbers.

## What changed in 8.0.0

- `search_memory` with no `budget`: the reply may be up to 28,000 bytes (16,000 before), so a
  complete reply fits: the saved records, earlier requests, notes and checkpoint history a
  search finds are no longer cut for room. With a reported context window it is still about 1%
  of it, never under 28,000 or over 65,536. A project whose always-applies rules need more gets
  them in full with 22,528 bytes kept for the results; `data.search_budget` gives `max_bytes`
  and `room_for_results`, and there is no `budget_note` (no budget was sent). A search that
  sends `budget.max_bytes` behaves as before.
- `checkpoint_task`: the short form (the note alone as `payload`) and `waiting_input`, as in
  "Copy-ready requests for the save cycle", step 4. The long form is unchanged.
- The task lease: a claim or a renewal lasts 30 minutes unless `lease_seconds` names another
  time (5 minutes before; 8.3.0: and stays this run's after that until another run claims the task). A checkpoint, and `request_capture` in mode `no_request_change`,
  need no `task_fence` and no claim: they are accepted when this run holds the live lease (a
  `task_fence` that is sent must still be the current one) and when nobody holds a live one;
  they are refused only while another run's lease is live. Every other saving call keeps its
  `task_fence` rule.
- With a message of the person the prompt hook may add a block that starts `PROJECT MEMORY
  RECALL`: up to `recall_on_message_max_bytes` (2,000) of labelled snippets from this
  project's saved records and checkpoint history (and from its chat copy, when it keeps one)
  that match the message's words, each with a pointer. History to check, never instructions.
  Nothing is added when nothing clears the score bar. `recall_on_message_enabled` (true)
  switches it, and the note on a standing instruction with it (`PROJECT MEMORY RULE?`, 8.3.0); it reads this project's
  memory only and never changes anything.
- A project can keep its own copy of what was said in its chats (`chat_copy_enabled`, off
  until the person switched it on): the person's messages and the AI's final replies, from the
  hooks. `search_memory` then returns `chat_history` as its last tier (up to
  `search_chat_max_items`, 4; only in the room the other tiers left): `items` with `text`,
  `said`, `who` (`person`, `ai` or, for what the app itself handed over, `app`), `app` and `exchange`, the copy's `reach`, and a `note` when
  nothing matched. `"chat_exchange": <number>` in a search request returns that exchange in
  full with the one before and after it (`data.chat_exchange`), cut to the reply's room and
  saying so (`cut_for_size`). Only this project's own searches read it. `chat_copy_enabled` is
  the person's own setting, asked once on the control panel: a value in the project's
  `config.yaml` is ignored. A memory that is read-only here (moved out, or a copy that was
  never moved in) adds nothing to its chat copy. Setup's Move takes the copy along in the move
  file unless the person unticks it.
- The checked copy of each store file (`memory.sqlite.bak`, `continuity.sqlite.bak`) is renewed
  before the first change after `store_backup_interval_hours` (24), not before every change
  (0 keeps that). A copy that fails its check still refuses the change; one that runs out of
  time does not, and the background chores make it.
- New continuity settings: `store_backup_interval_hours`, `recall_on_message_enabled`,
  `recall_on_message_max_bytes`, `chat_copy_enabled`, `chat_copy_max_mb` (500),
  `search_chat_max_items`.

## What changed in 7.8.0

- A copy-ready search request (above, "Recall, recovery and preservation", and in the
  AGENTS block's "Recall and sizes"): `request_id` and `expected_worktree_sha256` included;
  a search takes no `task_run_id` or `context_generation`.
- `search_memory`: a note in `provisional_notes` that the history tier also matched is marked
  `"also_in_history": true`. History leaves that text out (it is not shown twice), and when it
  does its `about` ends with a sentence saying so. Nothing else in either tier changed.
- `recovery_end` closes the accounting of an episode whose selected request is complete
  (stored lifecycle `completion_pending`) or paused, when sent that request's exact current
  reference, and of a task with no selected request (`"active_request_ref": null`). The reply
  adds `request_lifecycle` and `next_step`; the closure evidence records `request_lifecycle`.
  A refused end names the reference to use: `STALE_REQUEST` with
  `error.details.current_active_request_ref` (a reference, or null when no request is
  selected), `request_lifecycle`, `next_operation: recovery_end` and `retry_action:
  recovery_end_again_with_current_active_request_ref`; input waiting for capture gives
  `retry_action: capture_pending_input_then_recovery_end`. Ending still grants nothing:
  `prepare_context` and every save keep their checks (a checkpoint still needs the selected
  active request).
- `task_lease` and `task_lease_status`: a `task_id` that is not this run's own task is refused
  `SCOPE_MISMATCH` naming the right one (`error.details.expected_task_id`, `details.field:
  task_id`, `retry_action: correct_field_before_retrying`).
- The recovery card follows continuity `recovery_card_max_bytes` up to its top of 9,000
  bytes (default 2,000; before, anything above 2,000 was cut back to 2,000). The card still
  comes out of the recovery allowance, so a larger card leaves less room for the reads after
  it, including the first `prepare_context` under the must-have floor. Claude Code's hook
  prints the accounted card whole up to 9,000 bytes; other hook messages keep their
  2,000-byte ceiling.
- Search by meaning sends `options.num_ctx` 2048 (was 4096) with every embedding request.
  Notes longer than about 2,000 tokens are embedded from their first 2,000 or so. The
  provider fingerprint does not include it: stored vectors stay current.
- Families: a project linked under another by hand on the control panel is its child too
  (folders win); its family rows carry `"linked_by_hand": true`.

## What changed in 7.7.1

- Every search gives the always-applies decisions and rules in full again, whatever budget it
  sends, while they fit 131,072 bytes (`data.required_view`: `mode: "full"`, `items`, `in_full`,
  `full_bytes`). The budget sent is for the optional results, which keep at least 8,192 bytes of
  room past the rules; `data.budget_note` says when the reply went past the budget sent (a search
  with its rules can use up to 139,264 bytes). Past 131,072 bytes the rules come as the 6.7.1
  list, each line with the start of its summary, the ones matching the question or named in
  `exact_refs` in full as room allows. The 7.7.0 thin rulebook below is gone.
- Every reply is written in reading order: `ok`, `status` and `error` first, then `data` with
  `required` (the rules), `required_view` and `budget_note` first and the other fields sorted as
  before. Only the order of keys changed; parse replies as JSON.
- Project Memory Setup lets Codex read the whole of each project's AGENTS.md: it sets
  `project_doc_max_bytes = 65536` in Codex's settings when it is missing or smaller (Codex reads
  32 KiB by default, and a project's own instructions plus this block can be more).

## What changed in 7.7.0

- The thin rulebook (replaced in 7.7.1): every search lists every always-applies decision and rule as one line in
  `required` (`"indexed": true`: kind, id, version and up to 120 characters of summary; IDs alone
  when the budget is small; `authority` and `status` only when not "accepted"), with the ones
  named in `exact_refs` or matching at least half of the question's words in full (at most 10).
  `data.required_view` (`reason: "thin_rulebook"`) counts `items`, `in_full` and `by_summary`.
  Nothing is dropped; to read a line in full, search again with `exact_refs`; prepare_context
  still returns every one in full.
- A search that sends no `budget` gets about 1% of this chat's context window as its app
  reported it (4 bytes per token, at least 16,000 and at most 65,536 bytes; 16,000 when the window
  was never reported). `data.search_budget` (`max_bytes`, `basis`: `budget_sent`, `chat_window` or
  `window_unknown`, `window_tokens`) and `health_status` (`search_budget`, with a one-line `note`)
  say which and why. An explicit `budget.max_bytes` always wins.
- `memory_request_status` never refuses for the size of its request list: past 65,536 bytes it
  comes cut short (`has_more`, `requests_total`, `requests_listed`, `requests_in_full` and
  `data.request_list` with a one-line `message`), with the pending input, the revisions and every
  request's `ref` first, then as many requests in full as fit (the selected one first; one too big
  with its actions comes with `actions_omitted`). Its completion check no longer fails the status
  (`data.completion_check` says when it was skipped).
- A suggested `retry_with` never asks for more than its own operation accepts (65,536 for
  status, capture and select). A refusal of the request's own shape or scope (VALIDATION_ERROR,
  REBASE_REQUIRED, SCOPE_MISMATCH and the like) keeps its own code, message and details.
- `new_request_hint` (status, a `revise` capture, the prompt hook) once a request has been revised
  10 times or nears its size limit: start the next separate piece of work as a new request
  (`mode` `additional`, `select_new` true) instead of revising it again.
- Inside an open recovery, a read refused because input waits for capture comes back as
  REQUEST_CAPTURE_PENDING with that next step (it failed as RECOVERY_DELIVERY_INCOMPLETE with
  only `cause: RuntimeError`); a failed delivery names its reason in `error.details.reason`.
- Claude Code's own notices (a background task finished, a monitor event, another agent's message
  or hand-back) are recorded as host notices that change no request: no input notice, no priority
  checkpoint. A prompt with the person's own words in it is recorded as before.
- OpenClaw: a new host, `openclaw`, through Project Memory's own OpenClaw plugin (hook events
  SessionStart, UserPromptSubmit, PostToolUse, Stop, PreCompact and PostCompact; identity and
  numbers only, never message text). Chats are `openclaw:<session id>` (`.<lifecycle revision>`
  after `/new` or `/reset`). The host-side connector's OpenClaw mode registers the grant
  `openclaw_standing_grant` ("OpenClaw may save without asking"); `memory_discover` reports it,
  and with it off discover and a CURRENT_REQUEST_CAPTURE_REQUIRED refusal carry
  `data.openclaw_saving` (`active`, `reason`, `how_to_turn_on`). It accepts only `openclaw:` keys
  (`HOST_MISMATCH` otherwise). A checkpoint request reaches the chat as one revision pass at the end
  of a turn.

## What changed in 7.6.0

- Refusals name what to fix. A missing or malformed field gives `VALIDATION_ERROR` with `details.field` (and
  `details.minimum` and `details.maximum` for a whole number). A checkpoint or scope path that is absolute, leaves
  the project or goes through a link gives `SCOPE_MISMATCH` with `details.path` and `details.field: "path"`: send the
  same call again, same `operation_id`, with relative paths.
- `memory_request_capture` in a mode that takes no `active_request_ref` (`new`, `additional`, `no_request_change`,
  classifications) says so with `details.field: "active_request_ref"` and `details.mode`: send the same call without
  it. A `revise` must keep the request's `active_request_id` and `workflow_id`; otherwise it is refused
  `REQUEST_CLARIFICATION_REQUIRED` with `details.keep` (the two values to send) and `details.modes` (`additional`
  or `replace` for other work). `resume` of a request that is not paused names `details.lifecycle`.
  `memory_request_select` without `"selected": true` says to add it.
- The engine's own health status (through the local helper and the Cowork connector) now carries
  `automatic_checkpointing_note` too, as the MCP server's has since 7.5.0: one plain sentence for the state of
  automatic checkpoints. `unverified` is not a failure: keep saving AI-initiated checkpoints as usual.
- The background chores retire a chat delivery that has waited a week for a chat that has done nothing for a week
  (`reason: certainly_obsolete`, `waited_a_week_job_ids`). Such deliveries waited for good before, because a chat
  leaves read-only questions uncaptured. Memory content is never touched.
- The Cowork connector refuses a call that names another app's chat (`host_session_key` starting with `codex:` or
  `claude-code:`) with `HOST_MISMATCH`. A Cowork chat names itself `cowork:` plus an ID for this chat, as before.
- Family and project search say when a parent folder holds a Project Memory that Setup has not set up
  (`not_set_up`, with a plain note); its memory is never read.
- The watcher's facts file (`runtime/watch-facts.json`) also holds each task's last memory call time (at most once a
  minute), response sizes by app and operation, settings that could not be read or were edited outside Setup, and
  whether automatic checkpoints are on. A Cowork memory call refreshes it too. Counts, times and closed codes only.
- The control panel's look-alike finder compares the meaning fingerprints the project's search already keeps. No
  model is run and nothing is written.

## What changed in 7.5.0

- A complete recovery read with no fresh reading of the chat's size is no longer refused for the recovery allowance.
  `prepare_context` after a compaction (untagged, the complete baseline) always has the must-have floor: 32,768
  bytes unless Project Memory Setup's watcher raised it (49,152, then 65,536 at most). `data.recovery_budget` then
  carries `must_have_floor` (`floor_bytes`, `used`, `standard_max_bytes`). The ledger charges the read like any
  other and shows the overdraw (`overdrawn_bytes`); the saved allowance itself is unchanged, so an older engine
  reads every ledger row as before. Optional search results keep the ordinary allowance. Past the floor the refusal
  names the way out as before (`RECOVERY_BUDGET_EXCEEDED`, `details.next_operation` `recovery_end`,
  `details.episode_id`). A fresh reading that leaves no room is still respected.
  Why: the Claude Code desktop app runs no status line, so its allowance was always a 3,000-byte guess and the
  recovery card used about half of it: the first recovery read after every compaction was refused.
- That way-out refusal is now accounted in the ledger. Before, the ledger's check refused its fixed text and the
  reply said `recovery_accounting.state` `accounting_unavailable`, `cause` `ValueError`.
- The catch-up size (`prepare_context` and `resume_task` must-haves past the budget sent, 6.7.4) can be raised by the
  watcher when the person has not set it: 327,680, then 393,216 bytes at most. `budget_note.ceiling_bytes` names
  the ceiling that applied. A size the person set in the control panel or config.yaml is never overridden.
- The watcher's two files, `runtime/watch-events.json` and `runtime/watch-facts.json`, hold counts, times, record IDs,
  closed codes and one-way chat fingerprints only. Setup reads them; nothing is sent to the AI and no call changes.
- Correction: since 6.6.7 a later message classified `no_request_change` keeps a finished request finished. A
  `revise` or `replace` capture, or `memory_request_select` of it, reopens or supersedes it.

## What changed in 7.4.1

- Nothing in the API: 7.4.1 is a Project Memory Setup hotfix (the Families window closes again; the projects table's
  columns can be widened by dragging). Every call, reply and refusal works as in 7.4.0.

## What changed in 7.4.0

- Notices are about Project Memory only. The notice a hook adds to each new message in Codex and
  Claude Code ended "Read-only work: leave this notice pending, use read-only tools only (...)", which a Codex chat
  read as a ban on every tool and twice refused a calendar update and an email the person had asked for. It now
  says the notice is about Project Memory only: a request that only reads or asks leaves it pending and saves
  nothing; it never limits other tools and never asks the person to repeat permission they gave; it grants no new
  permission. Checkpoint requests end "This request is about Project Memory only: it grants no new permission and
  limits no other tool." instead of "No external action is authorized.", and the AGENTS block says memory never
  grants or blocks work outside it. No guard changed: capture, saves and their refusals work exactly as before.
- Search never leaves history out in silence. When the always-included rules come as an index
  (6.7.1, 6.7.4), the index keeps room for history's short note when it chooses how long its summaries are. When
  the reply is still full, the matching notes, the earlier requests, the lowest ranked results and then the rules
  given in full beyond the index give way until the note fits; when only the rules are left, the note comes past
  the budget sent, with `data.budget_note`, as the rules themselves would.
- With Project Memory Setup 7.4.0, the search for other apps reads Setup's own project list, never one found through
  the HOME its app starts it with.

## What changed in 7.3.0

- Families. A project set up in Project Memory Setup whose folder is inside another set-up
  project's folder is its child; the nearest enclosing project is its parent. Three read-only tools on a project's
  own connection hand the read to Setup's family search (one call, a worker per project from a verified copy of that
  project's own engine, as Setup's search for other apps runs); the connection itself still opens only its own
  memory (7.2.1's fence):
  - `memory_family`: this project, its family (name, relation, folder), the separate projects the person allowed it
    to read, and the other projects it could ask about.
  - `memory_family_search` (`query`, `intent`, `max_bytes`, optional `host_session_key`): the family, nearest first
    (parent and children, then further); each result names its project (`from`: "Codex (parent)").
  - `memory_project_search` (`project`: a name or folder, then as above): one other project. Family is read at once;
    a separate project only after the person allows it in Setup (Families...) or the control panel, once (the next
    search, within a day) or always for that pair. Until then: `ASK_FIRST` (the ask is recorded for the person).
  Other refusals: `OWN_PROJECT` (use `memory_search_saved`), `ROOT_PRIVATE` (a private project never shares, family
  or not), `NOT_A_PROJECT`, `FAMILY_UNAVAILABLE` (Setup older than 7.3.0). A child switched to separate in Setup
  does not share. Saving never crosses projects. Every family read goes in the read project's read log, naming the
  project that read it.
- Claude Code's context watch. The desktop app runs no status line, which was Claude Code's only reading of how
  full a chat is (7.2.1 had none there; the control panel said 0%). Without a status-line reading, the hook reads
  the chat's own transcript (the file named after its session, the tail only): the newest main-chain reply's
  usage, or the size Claude Code's compaction marker left. The window is the status line's when it reported one,
  else the most the chat held before its first automatic compaction, else unknown: no percentage, and a checkpoint
  is asked for every 40,000 tokens of growth (a fifth of a 200,000-token window). Automatic checkpoint requests now
  reach Claude Code chats: five or more tool events through the installed hook command plus a checkpoint from the
  same chat, saved while Setup's "Claude Code may save without asking" is on, read back, switch them on for that
  chat (growth while a reading is there, every five tool calls without one). Never native identity, source
  authority or a host qualification. Marked messages and the pick-up checkpoint after a compaction work as before.
- A new chat's session notice names its memory and family ("Memory: Project Memory, inside Codex. Also reads its
  family, read-only: Codex (parent).").

## What changed in 7.2.1

- A project's own connection (the MCP server started with `--root <project>`, a root that holds its own
  `project_memory/`, as Setup registers every project) opens only that project's memory: a `project_root` inside
  it whose folder, or a folder between it and the root, holds another `project_memory/` (another project's
  memory, or a backup copy of one) is refused like a folder outside the root, `..` and links included. With
  several roots the most specific one decides. The project's other subfolders resolve as before, and a root
  that is not itself a project (registered to serve the projects inside it) works as before.
- The Cowork connector leaves out a project the person marked private in Project Memory Setup: it is not listed,
  and any call for it answers `ROOT_PRIVATE`. Its own Claude Code and Codex chats are unchanged.
- Project Memory search for other apps (Setup's read-only connector) reads only the projects ticked for that app
  in Setup, never a private one: `NOT_ALLOWED_FOR_APP` or `ROOT_PRIVATE` otherwise, from the server and again
  from its worker. Both connections keep a read log in Setup's data folder (app, chat digest, operation, time).

## What changed in 7.2.0

- Checkpoint search (the memory bank, phase 1): every checkpoint saved in the project can be found, not
  only the newest 200. `search_memory` adds a `checkpoint_history` tier (`authority: history`) after
  `provisional_notes` and `past_requests`: what earlier checkpoints said at the time, by words and, when
  the question was embedded by the project's own search model, by meaning, ranked together. Each item has
  `text` (up to 500 characters, `truncated` when longer), `kind` (your constraint, completed step,
  evidence, objective, working on, next step, open question, hunch, note or test state), `saved` (the
  date of the newest checkpoint with that text; `first_saved` when it was first saved earlier),
  `checkpoints` (how many checkpoints held the same text), `task_id`, `app`, `checkpoint_id` and `matched`
  (words, meaning, or words and meaning). The tier also says `reach` (checkpoints searched, of how many,
  from which date, texts, texts with meaning), `matching`, `semantic_status` and `state`: `ready`,
  `building` (with a note: the oldest may be missing yet), `not_ready`, `blocked` (the project's
  background chores cannot prepare it: `blocked` is `chores_off`, `jobs_off` or `offline_copy`, and the
  note says why), `unavailable` or `skipped_for_time`. One search reads one consistent state of the
  index. History only: never rules, decisions or current instructions, and possibly out of
  date; check it against current files and records. At most 2 items come from one checkpoint, texts this
  reply gives as matching unsorted notes are left out (a note trimmed for size can still come as history),
  and a checkpoint the store no longer holds is never shown. `required` and `relevant` are unchanged and come
  first. When room is short, `past_requests` and matching `provisional_notes` give way first, down to room
  for history's first 2 items; notes shown only because nothing matched (`recent_unmatched`) come after
  history; then history is trimmed (`omitted_for_size`). When items are left out the tier has `retry_with`
  (`{"budget": {"max_bytes": N}}`: the budget at which nothing in the reply is trimmed, when that is at most
  65,536); when none fit it comes without items and without `about`, and `left_out` says so. Settings:
  `continuity.search_history_max_items` (default 14, 6 until 8.2.0; 0 to 20, 0 = off) and
  `continuity.checkpoint_search_enabled` (default true).
- The index is its own file, `runtime/checkpoint-index.sqlite`, rebuilt from the checkpoints whenever it is
  missing, damaged or from another project. Backups, update copies and Move leave it out. The background
  chores fill it a few seconds at a time, newest first, and only new texts get entries (a text repeated
  across checkpoints is stored once); a checkpoint that cannot be indexed is recorded as unverified and
  passed over. Meaning is added only while the project's search model is already loaded (asked again right
  before every batch, so the chores do not load it) and only by a search service on this computer, at 1
  byte per number; a text the model gives no usable vector for is skipped for that model.
- The 90-day clean-up of dead-end checkpoints (maintenance `cleanup`) also removes them from the index and
  says how many (`checkpoint_search` in its result).
- `health_status` and the health report have a "Checkpoint search" line (how far back it reaches, how much
  of it works by meaning, the size of its index), and so does a project's page in the control panel. The
  background chores' status gains a `checkpoint_search` step (counts and milliseconds only).
- The Claude Code hook acts only for Claude Code's own events. A `--host claude-code` hook
  call whose event carries another app's fields (`cursor_version`, `conversation_id`, `generation_id`,
  `workspace_roots`, `hookEventName`, `sessionId`, `workspaceRoot`), has no `session_id`, a
  `hook_event_name` that is not Claude Code's PascalCase form, or a `transcript_path` that is not a .jsonl
  inside a `.claude/projects` folder (or `CLAUDE_CONFIG_DIR`'s `projects`) records nothing and prints
  nothing (outcome `not_claude_code`). Environment variables do not decide it: a terminal's are inherited,
  and Cursor sets `CLAUDE_PROJECT_DIR` too. Project Memory Setup's hook dispatcher checks the same first.
- Project Memory Setup 7.2 can add "Project Memory search" (`project-memory-search`) to other AI apps:
  an MCP server with two tools, `memory_projects` and `memory_search`, for every project set up on that
  computer. It admits only `discover` and `search_memory` (refused in the server and again in its isolated
  worker with `READ_ONLY`), never passes on a saving grant or capability, and names each connection
  `host_session_key` `search:<app>:<id>` with `agent_id` root. Its searches are ordinary read-only
  searches, `checkpoint_history` included.
- API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Everything in 7.1.1 is included.

## What changed in 7.1.1

- Nothing changed for chats or in the engine: API 2, the tools, the stores and every refusal are as in
  7.1.0 (a version bump).
- Project Memory Setup 7.1.1 can keep Claude Code's chat logs for a year: cleanupPeriodDays 365 in the
  person's ~/.claude/settings.json (recommended, ticked by default when Claude Code is in the run). Only
  that key is written, through Setup's settings-fragment journal (backup, original kept, a change made
  meanwhile refused). A longer period the person set, a value an organization's policy sets, a settings
  file that is not valid JSON and a value that is not a number of days are left alone. What's left
  offers Change back (the original value, only if unchanged since); removing the Claude Code
  integration or uninstalling keeps it. Nothing in the engine reads those logs yet: they are kept for a
  later import (the memory bank).

## What changed in 7.1.0

- Nothing changed for chats: API 2, the tools, the stores and every refusal are as in 7.0.2.
- Hook events: when Project Memory Setup's own hooks run a project's hook, they name the events Setup
  registered for that app (PROJECT_MEMORY_REGISTERED_EVENTS), and the hook's own list (the environment
  it gives the helper, its heartbeat) is the manifest's events that are also in that list (Claude Code:
  SessionStart, UserPromptSubmit, PostToolUse, PreCompact, Stop; Codex: those and PostCompact). The list
  can only narrow; every event is still handled if a host sends it. Only the legacy version, status and
  continuity_status read-outs print that list, and on a durable schema 8 store they answer with the API's
  status, which has none: on today's stores nothing shows it (7.0.2's E2 likewise).
- Quick housekeeping after a save runs the captured request's summary embedding first, in its own jobs
  run, then the INDEX and continuity jobs with the time left. A search right after a capture finds the
  request by meaning on a busy machine too; jobs that do not fit wait for the next save or the
  background chores, as before.

## What changed in 7.0.2

- Nothing changed for chats: API 2, the tools, the stores and every refusal are as in 7.0.1.
- Status and healthcheck report as hook capabilities only the events a shipped hook manifest
  registers (Codex: no Interrupt; Claude Code: no PreModelSwitch or PostModelSwitch). Those events are
  still handled if a host sends them.
- The compatibility tools (MCP server started with --legacy-tools): memory_boot no longer reports
  "continuity configuration is incomplete" for settings that are read-time defaults, which
  memory_upgrade by design never writes into a project.

## What changed in 7.0.1

- The control panel shows where each memory came from. Its reads stay read-only (the engine's own
  read connections, no task, lease or ticket) and add: the chat that saved each version (a short hash
  of its host_session_key, never the key), a request's objective as the chat recorded it and the
  records its saved progress names as produced, and the chats each record was given, from the contexts
  the engine still keeps (`pm_contexts`: every context a save used, and the rest until they expire,
  24 hours by default). Nothing new is stored, and chats see no change.
- Nothing changed for chats: API 2, the tools, the stores and every refusal are as in 7.0.0.

## What changed in 7.0.0

- The control panel. Project Memory Setup's Control panel button opens the person's control panel in
  their browser. It runs on their computer only (127.0.0.1, Setup's own Python), for the person at the
  computer: it shows each project's memory, what waits for their OK and the settings only they change.
  It is not a tool: never start it, open its address, call it or read its files.
- Approvals in the panel. There the person can accept or decline a proposed decision or constraint,
  or retire an accepted one with a reason. Each is one guarded write through the engine's
  person-review route, which only the panel can call (no API 2 operation, MCP tool or command line
  reaches it): a compare-and-set on the version and payload hash the person saw, a new version whose
  provenance carries `approval_attestation` (`approved`, `actor` = the computer account, `source_ref`
  `control-panel:<session>:<operation>`, `method: "control_panel"`, `action`), a `pm_commits` receipt
  with `operation_type: "person_review"` and no task run, a change event, and the usual embedding and
  INDEX follow-up. Accept: proposed to accepted (it joins the always-applies set). Decline: proposed to
  rejected. Retire: operative to deleted, with the person's reason; its history stays. Treat these as
  the person's decisions: do not propose a declined or retired decision or rule again unless asked.
  Before the person can accept a proposal, the panel shows them everything in it, untruncated: every
  content field, its provenance, evidence and scope, exactly as chats are given it once it applies.
  Write proposals plainly and completely; nothing in them is hidden from the person.
- Settings only the person changes. From a project's 7.0 update, its continuity settings `enabled`,
  `checkpoint_interval_divisor`, `checkpoint_target_bytes`, `checkpoint_request_max_attempts`,
  `priority_checkpoint_enabled`, `priority_checkpoint_max_per_hour`, `v65_consolidation_enabled`,
  `consolidation_min_checkpoints`, `consolidation_park_after_days`, `recovery_allowance_max_bytes`,
  the new `catch_up_max_bytes`, and `embeddings.mode` come from Project Memory Setup's `settings.json`
  (beside its state, outside the project folder). The update carries the values `config.yaml` already
  had and never changes `config.yaml`; from then on its values for these keys no longer apply (the panel
  shows them as edits made outside it). Do not edit `config.yaml` or `settings.json` to change them: the
  person changes them in the control panel (Settings, the project). A chat uses new values from its
  next step. A settings file that cannot be read safely gives the defaults, never `config.yaml`'s
  values, until the person starts it again in the panel (the unreadable file is kept). Without an entry
  (before the update, or where Setup does not run) `config.yaml` decides, as before.
- `memory_discover` reports `data.person_settings` (`set`, `not_set`, `unreadable` or `none`) and
  `data.budgets`: `prepare_context_suggested_bytes` (131,072), `catch_up_max_bytes` and
  `search_must_haves_max_bytes` (65,536).
- Catch-up size: the smart budget's ceiling for `memory_prepare_context` and `memory_resume_task`
  (262,144 bytes in 6.7.4) is the project's `continuity.catch_up_max_bytes` (65,536 to 262,144, default
  262,144); `budget_note.ceiling_bytes` names the one that applied. Searches and status keep 65,536.
  Past the ceiling the refusal and its `retry_with` are unchanged.
- `config.yaml` is read as UTF-8 by every reader (two used the computer's own encoding: on Windows one
  accented letter stopped the engine for that project).
- Setup: a new project starts with the engine's own INDEX sizes (`context_budget` 100, 120 and 150 lines
  instead of 60, 60 and 60).
- Going back to 6.7.5 (Setup's Uninstall page, Go back): 6.7.5 does not read `settings.json`, so the
  project's `config.yaml`, unchanged by the update, decides again; reviews made in the panel stay as the
  ordinary versions they are. API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged.

## What changed in 6.7.5

- Moving a project to another computer (Project Memory Setup's Move tab). Setup, never an agent,
  runs the engine's `memory_v67_move.py`: Move out marks both stores moved-out, revokes open
  mutation contexts and writes one move file (`.pmmove`, an ordinary zip: both stores, the
  migration record, `config.yaml`, a read-me and `MOVE-MANIFEST.json` with every part's SHA-256 and
  the manifest's own seal). Move in checks the seal and every part, then gives the memory its new
  folder (`pm_store_path`), this computer and a new store epoch. As a restore does, it revokes
  every mutation context, marks task runs `restored_unbound` (their request is captured again),
  keeps request bindings as history only, fences task leases and cancels unfinished jobs of the
  old epoch; worktrees inside the project follow it to the new folder (Mac and Windows paths), and
  ones outside it are set inactive.
- A moved-out memory refuses every write with `MOVED_OUT` (`error.details.reason: "moved_out"`,
  `moved_out_at_ms`); reads work as before. The prompt hook answers in a moved-out project with
  `PROJECT MEMORY MOVED OUT` (outcome `moved_out`) and records nothing.
- A memory copied from another folder is refused with `SCOPE_MISMATCH` as before, now in plain words
  and with `error.details.reason: "memory_copied"`. From 6.7.5 a store also records the computer it
  lives on (`pm_store_host`, a salted hash of the computer's own ID, set by Setup and by Move in):
  a memory at the same path on another computer (a cloned disk) refuses writes with
  `SCOPE_MISMATCH`, `reason: "memory_from_another_computer"`. When the computer's ID cannot be
  read the check is skipped. Both texts end with the fix: Move in on Setup's Move tab.
- `memory_discover` reports `data.memory_location`: `state` (`here`, `moved_out`, `copied` or
  `other_computer`), `saving` and, after Move out, `moved_out_at_ms`. The folder and the computer
  are asked first: a copy of a moved-out memory elsewhere is `copied` or `other_computer` (Move in
  there), and only the original folder on its own computer is `moved_out` (Undo the move).
- In a copy that was never moved in, the prompt hook records nothing and answers `PROJECT MEMORY
  COPY` (outcome `copied`) or `PROJECT MEMORY FROM ANOTHER COMPUTER` (outcome `other_computer`).

## What changed in 6.7.4

- Smart budget: reads are not refused for size alone. A read's must-haves (the always-applies
  rules and the current request) come in full even past the budget sent, up to 262,144 bytes for
  `memory_prepare_context` and `memory_resume_task` and 65,536 for `memory_request_status` and a
  search, and `data.budget_note` says so: `past_requested_budget`, `requested_max_bytes` (and
  `requested_max_tokens` when sent), `granted_max_bytes`, `ceiling_bytes`, `suggested_max_bytes`
  and a one-line `message`. `prepare_context` also reports `budget_usage.past_requested_budget`
  and `granted_max_bytes`; `budget_usage.max_bytes` stays the budget sent. Optional extras
  (search results, notes, past requests) only use room within the budget sent. Past the ceiling
  the refusal and its `error.details.retry_with` are unchanged; guarded reads during an open
  recovery keep the recovery allowance's limits.
- A search whose always-included knowledge does not fit its budget lists it as the 6.7.1 index
  (`required_view.reason: "budget"`) instead of refusing, and past the budget only when even the
  list of IDs does not fit (`reason: "past_budget"`, with `data.budget_note`).
- A prompt that starts with `[Project Memory check]` (Project Memory Setup's check after an
  install or update, at most 500 characters) is answered by the prompt hook itself: it is not
  recorded or captured, and the hook asks for a short reply. A longer message after that prefix
  is an ordinary request.
- `data.milestone` names the engine's real version ("Project Memory 6.7.4 engine"; it said
  "6.6 engine" since 6.6.0).
