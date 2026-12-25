# Project Memory 6.6.2 release candidate

6.6.2 adds two things: Claude Code can save, when the person allows it for a
project, and a search that is too big for its response budget no longer fails
outright. API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged.
Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-6.6.1.md and RELEASE-NOTES-6.6.0.md still applies.

## Why

Claude Code's hooks capture each message and its checkpoints save, but its memory
calls carry no proof of which chat or turn they come from (Codex sends that with
every call). So `prepare_context` refused with `CURRENT_REQUEST_CAPTURE_REQUIRED`
and Claude Code could never save records or finish a request (LIVE-TEST-10).

## Engine

- **Claude Code standing grant.** The Cowork standing grant (6.5.1) now has a
  Claude Code twin. While the person's Setup switch "Claude Code may save without
  asking" is on for a project, the project's own memory server registers the grant
  for each call (it rereads Setup's private state file every time, so switching it
  off stops the next save). It covers `claude-code:` chats only; a Cowork grant
  never covers Claude Code and the reverse. Preparation reports `input_basis:
  standing_project_grant`, `current_request_bound: true` and
  `current_input_confirmed: false`; receipts record `input_basis.coverage:
  claude_code_standing_grant` and the grant. Completion can be verified as for
  Cowork. The grant is not an approval: decisions and rules are still saved as
  proposals for the person to approve.
- **Says why, and how to turn it on.** With the switch off, a Claude Code
  current-request preparation and `memory_discover` carry
  `claude_code_saving: {active: false, reason, how_to_turn_on}`. Reasons are short
  codes (`switch_off`, `project_not_set_up_for_claude_code`, ...); the file's
  content is never returned.
- **Where the switch lives.** Setup's own state file in the person's home folder
  (macOS: `~/Library/Application Support/Project Memory/installation.json`;
  Windows: `%LOCALAPPDATA%\Project Memory\installation.json`), never the project
  folder. The server reads it only if it is this account's own regular, unlinked
  file that nobody else can write; anything unexpected reads as off.
- **Rules.** A short "Claude Code" section in the always-loaded rules and a details
  section ("Saving from Claude Code (standing grant)") in AGENTS-DETAILS.md and the
  API reference.

## Search that does not fit its budget

A live 6.5.8 recall on a real project was refused with `CONTEXT_INCOMPLETE`
("Saved knowledge exceeds the response budget; no truncated result returned.").
Every search carries the project's always-included knowledge (accepted decisions
and rules) plus its results, and the two together did not fit the 16,000-byte
default. `max_records` limits only the results, and the refusal named no sizes and
a next step meant for saves.

- **Results shrink to fit.** The lowest-ranked results are dropped until the reply
  fits, and the reply says how many (`relevant_omitted_for_size`, also
  `retrieval.omitted_for_size`). The always-included knowledge is never cut.
- **A refusal says how big, and what to do.** Only when the always-included
  knowledge alone does not fit is the search refused. The refusal gives the sizes
  (`budget_bytes`, `needed_bytes`, `required_items`, `required_bytes`) and
  `retry_with.budget.max_bytes`, with `retry_action:
  repeat_search_with_retry_with_budget`. Above the 65,536-byte maximum it says to
  report it (`report_oversized_required_knowledge`). These numbers survive the
  bounded read diagnostic that hides memory content.
- **Rules.** One line in the always-loaded rules and a paragraph in the details.

## Setup

- **Claude Code saving switch.** A "Let Claude Code save without asking
  (recommended)" option when Claude Code is selected (on by default for projects
  Setup sets up for Claude Code, unless the person turned it off there before), a
  "Claude Code saving…" button for per-project changes, a "Claude Code saving"
  column in the project list and a "Claude Code saving" line on What's left.
  Removing Claude Code from a project ends its grant; nothing saved is deleted.

## Fixes

- The 6.6.0 release notes in the 6.6.1 package were mis-titled 6.6.1. Corrected.

## Known limits

- The grant does not prove which Claude Code chat a call comes from. The chat
  identity comes from the capture notice; the receipt says the input was not
  verified by the host. This is the same trust level as Cowork saving.
- Automatic checkpoint requests and a properly sized recovery allowance in Claude
  Code still need its status line (context readings).
