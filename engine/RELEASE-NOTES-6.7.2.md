# Project Memory 6.7.2 release candidate

6.7.2 is a fixes-and-polish release after 6.7.1 went out to its first real projects and a second Mac
(26 Oct 2026). The engine changes are small and answer what those first days showed: searches
that could not use meaning said only "unavailable", a long request could outgrow the budget its
preparation was given, and several messages from a chat without hooks were saved in arrival order
and flagged. For both packages (one source). API 2, durable schema 8, continuity schema 3 and
INDEX 2 are unchanged. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-6.7.1.md and earlier still applies.

## Search says why it could not use meaning (M1)

- When the question could not be searched by meaning, the keyword search still ran, but the reply
  only said `semantic_status: unavailable` (seen in a first Cowork chat while the health
  report showed the model loaded, and in a QA project while its model was still loading).
  `retrieval.reason` now says why: `search_model_slow` (the model used up its share of the read:
  still loading, or busy), `search_model_unreachable` (no answer: the local model service is not
  running or the model is not installed), `search_model_mismatch` (it answered with vectors of
  another shape) or `search_model_error`.
- `retrieval.no_saved_records` is true while the project has no saved records yet (requests
  aside), so a chat can say "nothing has been saved here yet" instead of "nothing found".

## A long request names the budget it needs (F67)

- A request with many actions and outputs (7 and 12 on 26 Oct) was refused at the documented
  65,536-byte budget with "Complete request inventory exceeds the inspection budget". The refusal
  now carries `error.details.needed_bytes` and `retry_with.budget` (raised to fit, rounded up to
  16 KiB, max_tokens too when it was sent): send the same call again with that budget. Past the
  largest budget it says to complete the request and start a new one.

## Message order without hooks (F63 follow-up)

- When several messages are captured together, their order follows each message's link to the
  chat's previous one. A link through a message that was filed as "no change" on its own in
  between (as Cowork's one-call message tool does) now still joins the chain, so those captures
  are a recorded chain instead of arrival order with a flag. (Setup 6.7.2's Cowork connector also
  names the chat's task run with each message, which is what lets the link be made at all.)

## Instructions

- The project block in CLAUDE.md and AGENTS.md is headed with the right version (6.7.1 shipped it
  still headed 6.7.0).
- The API reference documents the new search fields, the retry budget, and that the Cowork
  connector now also runs overdue background chores after a successful read where Cowork may save
  without asking.
