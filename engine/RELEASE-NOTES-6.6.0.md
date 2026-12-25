# Project Memory 6.6.0 release candidate

6.6.0 makes the automatic parts of Project Memory actually happen and keeps saved
facts true. It keeps API 2, durable schema 8 and continuity schema 3, so no store
migration is needed; upgrades take the usual paired backups. Not yet qualified on
a native host: the live Codex and Claude Code checks come after this candidate.
Read references/API-6.6.0.md and references/AGENTS-DETAILS.md for the protocol.

## Phase 1: quick wins

- **INDEX.md shows the real latest work.** "Latest durable work", the last-step
  pointers and the active-task list now order by time, not by the number inside
  an ID (a `SYN-` or `LT8-` record used to lose to an older `STEP-9`).
- **Housekeeping runs on its own.** After a memory call that saves to the main
  store, up to 5 of that task's due INDEX/continuity jobs run, within about a
  second. Never inside hooks, never after reads (search, context preparation and
  recovery reads stay read-only, even when a recovery read is charged to its
  allowance), never after an exact replay, and only a task's own jobs (the API-2
  worker boundary is unchanged). Settings:
  `continuity.housekeeping_max_jobs` (default 5, 0 switches it off) and
  `continuity.housekeeping_deadline_ms` (default 1000). Health reports the
  backlog under `housekeeping`.
- **Redaction keeps facts.** Card and IBAN numbers are blanked only when their
  check digits are valid (Luhn plus card-brand prefix and length; IBAN mod-97 plus
  country length), so timestamps, invoice numbers and other IDs survive. Bank
  names, SWIFT codes and keys that merely contain "pass" (`tests_passed`) are no
  longer blanked. "The password is ..." phrasing is now caught, keeping the words
  around it. Saves report `data.redactions` and a `CONTENT_REDACTED` warning in
  their receipt. Identity-metadata screening is unchanged.
- **Less text in every chat.** The AGENTS.md block is about 12 KB instead of
  35.8 KB (about 6,000 fewer tokens per Codex chat): every-turn rules and the
  copy-ready request shapes stay; the detailed protocol moved to
  `project_memory/references/AGENTS-DETAILS.md`. The per-prompt capture notice is
  898 bytes instead of 1,384, with the same safety rules.
- **Setup:** the status-line review hides the shell and invocation fields unless
  an existing status-line command needs them, and the step can be skipped so
  What's left can reach "All done". The user guide no longer lists an Intel Mac
  package.

## Phase 2: bookmarks, tidy-up, phantom chats, stuck recoveries

- **Bookmarks no longer wait for capture.** A checkpoint request is now raised
  while a new message is still uncaptured. The request tells the AI to capture
  first, then save; the save is checked against the request the capture returns.
  A genuinely different request still overtakes an open checkpoint request.
- **Tidy-up at the end of a job.** Completing a request with unsorted checkpoint
  notes now asks for one bounded pass and `consolidation: done`; `deferred` is
  for when a pass is not possible. Notes left unsorted for 7 days are parked:
  kept and still reviewable, but they no longer block offers or completion.
  Parking writes nothing (it is a read-time rule). Setting:
  `continuity.consolidation_park_after_days` (default 7, 0 switches it off).
- **No more phantom tasks.** A Codex chat whose host names a chat log that does
  not exist (helper sessions: one prompt, then Stop, no tools) gets no notice, no
  task and no injected text. In the 6.5.8 QA store these were 27 of 45 task runs
  and 27 of 30 pending notices. Setting:
  `continuity.automatic_binding_requires_transcript` (default true).
- **Idle empty task shells close.** Automatic task shells that never captured,
  saved, checkpointed or held a lease and sat idle for 24 hours are closed after
  any saving call, and their stuck follow-up jobs are retired (no other chat may
  run them). The calling chat's receipt lists exactly what was closed; a chat
  that comes back gets a fresh shell. Setting: `continuity.automatic_run_idle_hours`
  (default 24, 0 switches it off).
- **A stuck recovery times out.** A recovery with no recovery read for 2 hours
  stops pausing that chat's checkpoint requests and its recovery notice. Nothing
  is marked recovered: the next memory write still needs a fresh complete
  preparation. Health shows it under `recovery_controls[].stalled_recovery`.
  Setting: `continuity.stalled_recovery_timeout_minutes` (default 120, 0 = never).
- **Status reads cannot eat a recovery.** While a recovery is open, health and
  status reads are capped at 4 KB, so they cannot spend the allowance meant for
  recovered memory (one QA recovery spent 13.9 KB on a single health read; when
  its allowance was later cut, nothing was left for the memory baseline). Setting:
  `continuity.status_read_max_bytes_during_recovery` (default 4096).

## Phase 3: search finds what chats learned

- **Unsorted notes are searchable.** Search now returns `provisional_notes`:
  keyword matches from checkpoint notes across the whole project, your
  constraints first, then evidence and completed steps (hunches and open
  questions stay out). Each note names its task, date and state (unsorted,
  parked or kept provisional); notes already sorted are left out. They are
  labelled provisional and never count as authority. In the 6.5.8 QA store
  110 of 140 candidate notes were invisible to search. Setting:
  `continuity.search_notes_max_items` (default 5, 0 = off).
- **Past requests are searchable.** Search returns `past_requests`: earlier
  request summaries in the project, by keyword and by meaning, labelled history
  and never current instructions. Only a request's short summary is embedded
  (the same text its keyword index and INDEX.md already show); the request body
  never goes to the embedding model. A summary embeds once and stays valid as the
  request moves through plan, save and completion. Housekeeping runs one such
  embedding per save; with embeddings off nothing is queued and keyword matching
  still works. Setting: `continuity.search_past_requests_max_items` (default 5).
- `required` and `relevant` are unchanged, and both tiers are trimmed first when
  a search response budget is tight.
