# Project Memory 6.7.3 release candidate

6.7.3 is a small fixes release after 6.7.2 (27 Oct 2026). In one busy project a Codex chat
got a follow-up message while its first request was still open, was steered away from the right
capture mode by the refusals, and stopped saving for that turn until the user asked (F68); another
chat in the same project could not prepare a save at the documented budget, and a search returned none of its
results. Nothing was lost and every guard held; the refusals now say what to send, and the
budgets fit. For both packages (one source).
API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged, so any 6.x project updates
straight to 6.7.3. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-6.7.2.md and earlier still applies.

## Capture refusals name the way forward (F68)

- A follow-up while a request is open: `mode` `new` used to be refused with only "Use additional
  or replace when unfinished requests exist." It now says that a follow-up to the same job is
  `revise`, and `error.details` carries `open_requests` (each one's `active_request_ref`,
  `workflow_id`, `lifecycle`, `selected`, the selected one first), `modes` and `how` (what each
  mode needs). Sending `revise` with the named reference works.
- `additional` or `replace` without `select_new` used to say "Explicit foreground/background
  choice required."; it now names `select_new` (`details.fields`) and what true and false do.
- An unknown `mode` lists the eight modes (`details.modes`, revise first).
- The "PROJECT MEMORY CAPTURE NEEDED" notice says a follow-up to the open request is `mode`
  `revise`.
- Error messages stay under 300 characters (longer ones are cut); the full guidance is in
  `details.how`.

## Budgets that fit

- That project's 62 always-included decisions (imported from an older memory, about 61 KB) made every
  preparation at the documented 65,536 bytes need about 67,400. The project instructions and the
  API reference now give `memory_prepare_context` 131,072 bytes.
- A preparation whose required context does not fit the budget sent (that project: 16,000 bytes sent,
  67,305 needed) now carries `error.details.retry_with`, like a long request's inventory (F67).
- A search whose always-included knowledge fits but pushes out its own results (that project: at
  61,440 bytes none of five results came back) lists that knowledge as an index, every item named
  and none left out, the way a search already does when it is too large for any search (6.7.1),
  when that returns more of the results: `required_view.reason` is `room_for_results`. The
  knowledge still comes in full in `prepare_context`. Projects with smaller always-included
  knowledge are unchanged.
- A request status that does not fit its budget names one that does (`retry_with`, up to the
  65,536-byte status maximum) or says to name one request with `active_request_id`; during an
  open recovery the bounded read diagnostic keeps that text and budget.

## Not changed

- Replies still carry `milestone: "Project Memory 6.6 engine"`; it names the contract milestone,
  not the release, and is left as it is.
- Always-included knowledge is not trimmed or re-scoped: retiring a rule or narrowing it to a
  topic needs the person's approval (that project: about 27 standing rules, about 25 that matter only
  for one piece of work, about 10 stale one-offs). A review page is planned for the 6.8 control
  panel.
