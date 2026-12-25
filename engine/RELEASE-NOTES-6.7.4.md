# Project Memory 6.7.4 release candidate

6.7.4 changes how every memory read is sized (28 Oct 2026). Until now the AI had to guess how much
room to ask for when it read memory, and a project whose must-haves grew past that guess was refused
and had to ask again (6.7.2, 6.7.3). From 6.7.4 a read is not refused for size alone: its must-haves
always come, and the reply says when it went past the budget. With Project Memory Setup 6.7.4 (a
tidier uninstall page, Terms of Use in Help, a check step for projects whose hooks have not run yet).
For both packages (one source).
API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged, so any 6.x project updates
straight to 6.7.4. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-6.7.3.md and earlier still applies.

## A smart budget for every memory read

- Every read reply is split into must-haves (the always-applies rules and the current request) and
  extras (search results, notes, past requests). The must-haves always come in full, even past the
  budget sent, up to a ceiling: 262,144 bytes (about 64,000 tokens, the engine's existing limit for
  a preparation) for `prepare_context` and `resume_task`, and the 65,536-byte maximum for
  `request_status` and a search. Extras only use room within the budget sent.
- A reply that went past its budget says so in `data.budget_note`: `past_requested_budget`,
  `requested_max_bytes` (and `requested_max_tokens` when sent), `granted_max_bytes`,
  `ceiling_bytes`, `suggested_max_bytes` (the budget to send next time) and a one-line `message`.
  `prepare_context` also reports `budget_usage.past_requested_budget` and `granted_max_bytes`;
  `budget_usage.max_bytes` stays the budget sent.
- Example: a real chat sent 16,000 bytes for a 67,305-byte context on 27 Oct 2026 and was refused.
  It now gets the context in full at about 68,000 bytes, with a note to send 81,920 next time.
- A search whose always-included rules do not fit its budget in full lists them as the 6.7.1 index
  (every rule by ID and the start of its summary, none left out) with the longest summaries that
  fit, and its results get the room left (`required_view.reason: "budget"`). Only when even the list
  of IDs does not fit does that list come past the budget, with no results
  (`reason: "past_budget"`) and a budget note.
- Past the ceiling nothing changes: a preparation is refused `CONTEXT_INCOMPLETE` with
  `error.details.retry_with`, which names a budget that fits (up to 1,048,576 bytes). Guarded reads
  during an open recovery keep the recovery allowance's own limits, so a chat that was just
  compacted cannot be flooded.
- No reply is ever clipped: the must-haves come whole or the read is refused, as before.

## Setup's check prompt is a check

- Project Memory Setup 6.7.4 lists the projects whose hooks have not run the new version yet and
  gives the person a short prompt to send in a new chat there. A prompt that starts with
  `[Project Memory check]` (at most 500 characters) is answered by the prompt hook itself: it is not
  recorded or captured, no task is opened, and the hook asks the agent for a one-line reply. The
  outcome record says `prompt_check`, which Setup counts as a run seen. A longer message after the
  prefix is an ordinary request.

## Smaller fixes

- Replies name the real engine version: `milestone` is "Project Memory 6.7.4 engine" (it said
  "Project Memory 6.6 engine" from 6.6.0 to 6.7.3).

## Not changed

- The documented `prepare_context` budget stays 131,072 bytes: it is the room for extras, and the
  must-haves no longer depend on it.
- Always-included knowledge is not trimmed or re-scoped; that needs the person's approval (planned
  for the 6.8 control panel).
- Past the ceiling, the proposed index of always-applies rules for a preparation is not built:
  a preparation hands out the authority to save, so it still needs every rule in full.
