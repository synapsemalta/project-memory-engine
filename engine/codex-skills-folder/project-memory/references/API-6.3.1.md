# Project Memory 6.3.1

This patch keeps API 2, durable schema 8, continuity schema 3 and INDEX 2. Use
MEMORY_DIRECT_IO=1 for every local WAL caller. Preserve project/epoch identities,
both stores, all history and vectors, backups and the existing explicit INDEX policy.
The exact binding, current-input and receipt workflows in API-6.2.1.md still apply.

## Working details after compaction

Supported `resume_task` inspection returns `checkpoint.working_details` when the
checkpoint belongs to the same project, epoch, owner, task, scope and exact intent
and there is no pending input. It includes all saved working fields, notes, questions,
test state and the saved workspace observation, with the immutable checkpoint hash,
request reference and original/recovered generations. Nothing is silently clipped.

A prior context generation is classified `old_context_generation` and can supply
provisional historical support. It never restores an approval, becomes the current
request, proves an effect completed, or grants permission. Current captured intent
and fresh evidence remain authoritative. Pending inputs and incompatible checkpoint
bindings withhold these details with a reason. Unconfirmed inspection is not a
mutation context. `prepare_context` still needs fresh genuine native confirmation.

Prepared contexts include eligible working details within the existing 16,000-byte
default budget (65,536-byte maximum). Oversize complete content refuses with
`CONTEXT_INCOMPLETE` and a minimum-byte diagnostic; no mutation context is registered.
Byte counts are UTF-8 canonical JSON sizes, not exact token counts. Checkpoint changes
during preparation invalidate that attempt.

Promotion remains explicit, request-bound and current-generation-only. After an
actual context reset, review eligible historical content and explicitly rebind a
checkpoint using the supported operation before promotion. A rebind cannot silently
adopt a changed request reference. Reserve its source action, prepare a valid context,
promote, retain the original receipt, and run only its bounded follow-up jobs. Do not
retry a committed effect with a new operation ID.

## Native form observations

An advertised MCP form capability is not proof a form was displayed. Native
diagnostics now separate absent metadata/capability, SDK absence, host `decline`,
host `cancel`, incomplete acceptance, `current=false`, timeout and transport errors.
A decline/cancel response alone does not identify a human decision. MCP does not
generally report whether the UI appeared; this remains `ui_displayed=unknown`.
Only the exact accepted current-input response can satisfy the existing provider.
Never generate or type it for the person. New input, scope changes, resets and stale
invocation evidence remain barriers.

If no form appears, retain the structured diagnostic and host build/version. Check
whether the host permits form requests in its current permission mode. Some Codex
policies can decline an elicitation without showing UI. A missing capability or
disabled host interaction cannot be repaired by treating a model assertion as human
consent. Do not change approval policy automatically or invoke terminal confirmation.
Leave protected memory deferred_unverified and continue independently authorized work.

## Installation and qualification

The GUI installer is part of this 6.3.1 package. It reuses verified components,
updates selected integrations and preserves project data. Unchanged hook entries
are not rewritten; changed definitions may need genuine host trust again. The
same upgrade path applies whether the user downloads a package or a future update
button obtains it. Downgrades are refused; future schema migrations need their own
tested paths.

Source/fixture tests and native protocol transport tests are separate from real
desktop interaction. Handoff remains disabled and qualified_profiles stays empty.
No full native desktop qualification is claimed by this package.
