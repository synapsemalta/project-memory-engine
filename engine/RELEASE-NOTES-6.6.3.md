# Project Memory 6.6.4 release candidate

6.6.3 fixes the three problems live test 12 (Claude Code on 6.6.2) found, and fills two
documentation gaps that made both Codex and Claude Code read engine source. API 2,
durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Handoff stays disabled
and qualified_profiles stays empty. Everything in RELEASE-NOTES-6.6.2.md and earlier
still applies.

## A Claude Code session's hooks stay with its project

- Claude Code's hook `cwd` follows every `cd` its shell makes, into a subfolder or into
  another project. Until 6.6.2 Setup's global hook dispatcher and the engine's routing
  required `cwd` to be the project's top folder exactly, so one `cd
  project_memory/scripts` silenced every later hook: the next message was not
  captured, nothing happened at /compact and no recovery card arrived.
- `CLAUDE_PROJECT_DIR` stays at the folder the session started in (the folder the
  status line already used). When that folder is an activated project, every hook of
  the session now goes to it, wherever the shell is: a subfolder, a folder outside the
  project, or another project's folder. One chat never splits across projects.
- Nothing else changes. Codex (whose `cwd` never moves), and a Claude Code session that
  did not start in an activated project's top folder, keep the exact top-folder rule.
  Registration and helper verification are unchanged, and a session whose start folder
  is not activated for Claude Code still does nothing.
- The pieces: Setup's dispatcher (`hook.py`), the project helper (`continuity_hook.py`)
  and the engine's routing (`memory_v621_binding.session_folder`) make the same choice.

## Completion is not blocked by unrelated changes

- Completing a request proves that its save reached INDEX. 6.6.2 also demanded that
  INDEX be exactly current. Any later, unrelated write that marks INDEX dirty without
  queuing a refresh (in live test 12, a Codex helper chat opening an empty task, which
  inserts a session row) refused every `request_complete` with
  `COMPLETION_EVIDENCE_INCOMPLETE`, and turned completed requests back into
  `completion_revalidation_required`.
- Effect proofs now ask whether the published INDEX includes the save: projected
  revision at least the job's, with the same format, generator, configuration and
  content hash. Workers still use the strict rule when deciding whether to render.

## Fenced tasks say what to do next

- A tidy-up pass needs the task lease, and the lease outlives the pass, so every later
  save in that task carries `task_fence`. In 6.6.2 a missing `task_fence` was refused
  "Current task ownership and a live fence are required." (code `FENCE_EXPIRED`), and
  the model concluded that a live lease had expired.
- `FENCE_EXPIRED` now names its cause in `details.cause` (`task_fence_missing`,
  `task_fence_stale`, `task_lease_expired`, `task_lease_released`,
  `task_lease_other_owner`), the fence and the next call in `retry_action`. The fixed
  messages survive the bounded read diagnostic.
- `consolidation_end` reports the `task_fence` that later saves carry.

## Rules and references

- Always-loaded rules: a tidy-up pass needs the task lease (claim, prepare again, begin,
  disposition, end) and later saves carry `task_fence`; a copy-ready search request;
  `request_complete` carries `task_fence` while the task holds a lease.
- Details and API reference: "Tidy-up pass, step by step (6.6.3)" with every call
  shape, and "What changed in 6.6.3".

## Setup

- The frozen self-test now expects the 6.6.2 window (6 project columns, 7 What's left
  steps). 6.6.2's first Mac build stopped at this check although the window was fine. A
  new test holds `main.py`'s numbers to the real window.

## Known limits

- Automatic checkpoint requests still do not fire in Claude Code. Its context readings
  arrive through the status line, but no compatibility reference qualifies the meter,
  and the tool-gap fallback can only be verified from Codex's native identity. This
  needs a Claude Code evidence path (planned for 6.7).
- Codex helper chats still open an empty task shell (F6). They no longer block
  completion, and the 24-hour idle sweep closes them.
- Jobs queued for other, older receipts stay queued. They belong to other tasks and are
  left alone.
