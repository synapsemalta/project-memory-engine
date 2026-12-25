# Project Memory 6.2.1 integration

API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged. This is an
additive API-2 patch, not a new native desktop certificate.
Handoff remains disabled. Source-qualified 6.2.0 certificates do not cover it.

## Explicit native hook binding

Discover the exact project, epoch and registered worktree. Check that the installed
helper advertises native_task_binding_available. A 6.2.1 skill alone does not add
these operations to a 6.2.0 helper or upgrade its command hooks. If unavailable,
retain explicit task IDs for the older helper and report deferred memory honestly;
do not auto-upgrade. Open the actual task
using API-2 `task_open`, then call `task_bind` with:

```json
{
  "api_version": 2,
  "request_id": "fresh-transport-uuid",
  "operation_id": "stable-effect-uuid",
  "project_id": "discovered-project",
  "store_epoch": "discovered-epoch",
  "host_session_key": "codex:actual-chat-id",
  "agent_id": "actual-agent-id",
  "task_run_id": "explicitly-opened-task-run",
  "context_generation": 0,
  "worktree_id": "registered-worktree",
  "expected_worktree_sha256": "exact-discovered-fingerprint",
  "expected_binding_revision": 0
}
```

The illustrative UUID/hash placeholders must be replaced with actual observations.
`task_bind` writes a receipt and a durable routing entry atomically. Its domain is
project, epoch, host/chat, agent, worktree ID and canonical root. It does not capture
input, clear pending notices, prepare context, authorize memory writes or attest
identity. Existing tasks can bind without creating replacement tasks. It is an
administrative routing control, available before current-input confirmation.

Use `task_binding_status` with the same explicit task, generation, worktree and
fingerprint, without operation_id or expected_binding_revision, to inspect the
current routing revision read-only. To switch tasks, bind the new exact owned run
with that revision. Opening another task does not change the existing binding.
A stale revision refuses. Replaying the original operation returns its historical
receipt without changing the current route. Inspect status to determine the route
in use now; a historical bind receipt is not current-state proof.

Hooks resolve this receipt-backed entry from actual session/agent/cwd observations.
They never enumerate tasks to select a newest or only task. A conflicting explicit
hint, changed epoch/root/fingerprint, missing binding or closed task refuses routing.
A user-input arrival is still saved as unbound if routing cannot be established;
it is not silently assigned to another task. After binding a fresh chat, explicitly
bind its already saved first notice using notice_bind, then capture it. Subsequent
notices use the persisted route. Restarts reuse routing; compaction resets context
without deleting the route. A new worktree observation requires explicit recovery.
Use registered worktree roots for hook cwd; a subdirectory is deliberately refused.

## Native MCP confirmation

The supplied MCP server registers a real SDK-backed form provider per tool call,
using `mcp.server.lowlevel.server.request_ctx`, not tool arguments. It reads the
host's `x-codex-turn-metadata` (chat and turn), negotiates form elicitation, and
calls `ServerSession.elicit_form` on the live host session with the related native
request ID. The core runs in a worker thread while the host form remains responsive.
MCP SDK 1.30.0 is the tested runtime installed by UPGRADE.py.

Discovery also returns `native_session_observation` from the actual MCP request, so a fresh chat can bind its real session without searching for a latest task or depending on a shell environment variable. This observation grants identity only, not input coverage. Native task-owned calls naming a different chat are refused before storage access.

Use `prepare_context` directly. Its one form covers initial and final validation in
that invocation, so a separate confirmed resume/reconcile is unnecessary. Status,
discovery and resume calls do not open forms. Default preparation allows the core's
maximum 30-second deadline. The checkbox has no preselected approval. Only an actual
host `accept` response containing exactly `current: true` can confirm. Decline,
cancel, timeout, missing metadata/capability, a foreign chat or incomplete response
leaves memory unverified. The agent must never provide the user's form response.

Coverage `mcp_form_explicit` is human confirmation of the saved request including
all latest instructions, including queued input. It is **not automatic enumeration
of the host queue**. Host metadata authenticates the request channel, not semantic
accuracy or queue completeness. The form presents the objective, dates, outputs, completion checks and task/worktree.
The complete project/epoch/chat/agent/task/worktree binding and generation, input
and binding revisions are validated internally; the user does not retype IDs.
Core and adapter both validate this coverage, exact request/ref/snapshot, host
identity and fresh invocation nonce. Any newly delivered input, changed binding,
compaction or changed evidence invalidates acceptance. No approval survives another
invocation, restart or chat. A native response confirms memory context only and
never grants sending, publishing or payment permission.

Discovery reports `native_mcp_confirmation_available` for the real current MCP
request. CLI-only callers and hosts without the required metadata/form capability
have no provider. Their recovery result is deferred/unverified, not an instruction
to open a terminal. The explicit human-operated CLI `--confirm-current-input`
fallback remains available. Do not invoke it routinely or type its response.

The optional application-owned `memory_v621_host_input.registration` bridge remains
available to embedding hosts with an independent authoritative input reader and
real UI. Its `host_current_input` coverage requires a complete exact ordered PM
input inventory, empty queued/undelivered input, matching scope/generation and host
instance/build/revision. It re-reads after the human response and at final acceptance.
Incomplete, newer, duplicated, stale or foreign input refuses. It must not echo model
JSON or infer complete coverage from hook heartbeats. This optional bridge does not
replace the supplied MCP form provider or automatically qualify a host deployment.

## Status-message classification

`request_capture` accepts optional `classify_subset: true` only with
`mode: no_request_change`. Supply the exact selected event IDs and the hash of the
**entire** pending set. Only selected, owned, bound notices become classified;
all others remain pending and keep recovery/mutation blocked. The subset does not
change intent, infer message order or confirm current input. Semantic revision,
replacement, cancellation and new requests still require the entire exact pending
set and existing explicit ordering rules. Read-only turns must not classify notices.

## Upgrade

Run the top-level UPGRADE.py from the correct platform archive. Planning is read-only.
Application requires one explicit `--apply --quiesced` after other callers have
stopped. The installer admits only existing schema 8/3 pairs, verifies archive
integrity, takes paired online SQLite backups while both databases have write
reservations, checks complete logical preservation, and replaces helper/docs/MCP
files. Config, history, vectors, project ID, epoch and journal modes are preserved.
It adds a managed local MCP registration with approval policy scoped to memory tools;
it never changes global command approvals or fabricates hook trust. Restart the chat
once after installation. New or older-schema installations need their documented
setup/migration first. See START-HERE.md for the exact commands and recovery boundary.

## Independent user-authorized work

Project Memory's readiness gates apply to protected memory records and reliance
on recovered intent. They are not a second authorization gate for a clear current
instruction to use a browser, connector or ordinary file tools. Continue work
independently authorized by that instruction and host policy, verifying application
state normally. Report deferred memory persistence and completion as unverified.
Do not infer missing instructions, clear unresolved notices, claim a save succeeded,
replay unknown effects, or invent permission to send, pay or publish. Explicit
read-only requests leave automatic notices pending and never create/classify tasks.
