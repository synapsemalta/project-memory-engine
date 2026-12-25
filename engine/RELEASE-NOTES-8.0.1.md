# Project Memory 8.0.1 release candidate

8.0.1 (November 2026): tidy-up passes save what lasts. Until 8.0.0 a pass could only keep or drop
checkpoint notes; the steps it was given named no call that turns a note into a lasting record, and
the route that could only took records under an output the request had declared. Passes sorted notes
and permanent memory did not grow. API 2, durable schema 8, continuity schema 3 and INDEX 2 are
unchanged, and so is every stored format. Going back to 8.0.0 works as before (records a pass saved
stay; a pass that is open ends as deferred). Handoff stays disabled and qualified_profiles stays
empty. Everything in RELEASE-NOTES-8.0.0.md and earlier still applies.

## A pass that promotes

- `memory_consolidation_disposition` takes `promote` (a step, a task or an artifact: saved as a
  lasting record) and `propose` (a decision or a rule: saved as proposed, so it waits in the person's
  Review and applies only after they accept it; nothing an AI sends can accept it).
- Several notes that say the same thing go into one record (`origins`). The note's own words stay
  with the record.
- The engine makes the anchor checkpoint, the planned batch, the guarded save and the read-back
  itself, through the same operations as before and with the same checks and receipts. One receipt
  names the records made. The longer route stays for callers that use it.
- The same call sent again finishes an interrupted one and makes nothing twice. A refused save gives
  the notes back to the queue and says what stopped it.
- What a pass saves goes under an output of its own, `memory-tidy-up`, which a request does not have
  to declare. Only the planned batch of an open pass can use it.
- At most 20 proposals wait for the person per project (`review_proposals_max`). Past that a propose
  waits: its note stays in the queue.

## Instructions that say what to do

- The rules block, "Tidy-up pass, step by step", the API reference and the hooks' offer are written
  around one sentence: save what lasts, propose what should be a rule, drop the rest. Each has the
  call that promotes, ready to copy, and says what kind of note becomes what.
- A message marked important that is a decision or a standing instruction is proposed in the same
  turn, not only noted.

## A pass that shows what it did

- `memory_consolidation_end` counts the pass (promoted, proposed, kept, dropped, left) and says it in
  words. A pass may still end with nothing promoted; the reply then says so.

## Catching up on what piled up

- A pass sorts the notes of its own chat. Notes of earlier chats that never became lasting memory are
  now kept in a project-wide list by the background chores, grouped when they say the same thing: by
  meaning with the project's own search model (its stored search vectors; no model is called for
  this), text by text without one. A group knows how often it was said and when last.
- `memory_consolidation_queue` with `"source": "history"` serves the waiting groups to any chat of
  the project: what the person said as constraints first, most-said first. A chat restates a group in
  its own checkpoint and saves it through a normal pass; nothing is saved without a chat reading it.
- The control panel has a Catch up button on a project's page that runs one dedicated chat of an app
  the project already uses, until nothing waits, Review is full or Stop is pressed.

## Numbers that show whether a project learns

- Health, the background chores' report and the control panel show what passes saved and proposed in
  the last seven days and how many earlier notes wait.
- A new watcher rule: passes ran for a week, sorted 30 notes or more and saved none.
## The checkpoint a hook asks for saves at the first try

- A checkpoint request asks a chat to send the note alone as payload, with the request's
  `checkpoint_request_id` and `operation_id`. In 8.0.0 that exact call was refused (`IO_ERROR`,
  message `'active_request_ref'`) and saved nothing; a chat had to add `active_request_ref` by itself,
  and one that did not lost that checkpoint. The call now saves, and the checkpoint request is linked
  to the request reference the engine fills in. A call that sends `active_request_ref` works as before.

## Smaller changes

- The tidy-up queue and a search's unsorted notes no longer list the copies an anchor checkpoint
  carries forward.
- A save that a pass reserved and never made no longer keeps a request from completing.
- With search vectors switched off, a record a pass saved counts as complete without a vector, as
  the project's setting says.
