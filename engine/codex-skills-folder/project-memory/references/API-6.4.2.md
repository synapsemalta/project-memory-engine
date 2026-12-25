# Project Memory 6.4.2

Installer and engine version: 6.4.2. API 2, durable schema 8, continuity schema 3
and INDEX 2 are unchanged. Preserve both stores, history, vectors, paired backups,
project/epoch identities, configuration, explicit INDEX policy and handoff settings.
Use MEMORY_DIRECT_IO=1 for every local WAL caller. No live project is upgraded by
extracting this source. Handoff remains disabled; full native qualification is false.

## Routine saves from the current conversation

A clear current user request authorizes its stated work under the host's policy.
Do not ask a person to reconfirm that same instruction merely to save it in memory.
The Codex MCP adapter now records its actual native chat/turn identity on a
request_capture receipt. These values come from the SDK RequestContext, never
from model-supplied JSON. Identity establishes the channel, not semantic accuracy.

Discover and bind the exact project/chat/task/worktree. Capture or explicitly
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
Reconcile actual instructions and evidence before making a current checkpoint
and promoting verified details. The native current-turn capture, generation and
source guards remain enforced. Saved progress is not proof of an external effect.

Automatic host notices and counters are distinct from agent-initiated writes.
If memory recovery is unavailable, continue independently clear, user-authorized
work under host policy and report the affected memory operation honestly.
Consult the delivery report for isolated, hosted-OS and native desktop evidence.
Neither synthetic metadata nor a passing fixture is a native desktop pass.
