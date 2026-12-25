# Project Memory 6.7.1 release candidate

6.7.1 fixes what the first real Windows PC and the 6.7.0 live tests found: saving on Windows
was slow, the background preparation of notes for search by meaning stalled on computers
without a usable graphics card, a project whose always-included rules no longer fitted a search
reply got no search results at all, and requested saves in Claude Code were sometimes declined.
For both packages (one source). API 2, durable schema 8, continuity schema 3 and INDEX 2 are
unchanged. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-6.7.0.md and earlier still applies.

## Search always answers (F64)

- When a project's always-included decisions and rules (accepted ones, and old notes migrated
  as operative) no longer fit a search reply, the search used to be refused with nothing
  returned (seen on a Windows project with 78 of them, 121 KB). Now every one of them is listed
  by ID and summary (none is dropped; summaries are shortened to 200, 120 or 60 characters, or
  left out, until the list fits), the ones matching the question and any asked for by exact_refs
  come in full, and the search results come with them. `data.required_view` says how the list
  was made. Any listed rule can be opened in full with one more call.
- A project whose rules fit is answered exactly as before. When the list needs more than the
  request's own budget, the refusal says which budget to ask for; only when even the IDs need
  more than 64 KB can they not be listed, and the refusal says so.

## Notes for search by meaning on slower computers (W33)

- On a PC with no usable graphics card (the search model on the processor, about 2.5 seconds a
  note) the background preparation stalled: 88 steps, no note done. Each 20-second step sent 8
  notes at once, they needed about 20 seconds, the request ran out of time and was logged as
  "model unavailable", and the next step sent the same 8 again. Before that, the 3-second
  housekeeping often ran out of time on the slow PC and skipped the notes step altogether.
- Now the plan keeps the time one note takes and sizes each request to fit the step; a request
  that runs out of time while the model works is "too slow", not "unavailable"; a single note
  too long for a step is set aside (Finish now in Setup prepares it) so it cannot hold up the
  others; the notes step also runs after busy housekeeping; and on Windows the housekeeping gets
  6 seconds instead of 3. A fast computer sends exactly the batches it sent before.

## Claude Code

- A checkpoint request in a Claude Code chat now says plainly that the project's own rules ask
  for these saves, that they are part of the work and need no confirmation from the person, and
  how to load the memory tools if they are not loaded yet. In the 6.7.0 model tests some Claude
  models declined requested saves for exactly those reasons. Other apps keep their wording.
- The last reminder of a turn is kept for its end: tool events may use only one of the two
  capture reminders, so a chat that ignored the first still gets one at its Stop.
- The checkpoint interval setting (checkpoint_capacity_tokens) no longer also caps the context
  size used for recovery and context sizing; those now use the model's own window and
  compaction limits (context_capacity_tokens). A low interval set for testing had made
  recoveries refuse with RECOVERY_BUDGET_EXCEEDED.

## Clearer refusals and instructions

- A path refusal says paths are relative to the project folder (src/app.py, not /Users/... or
  C:\...), to fix them and send the same call again with the same operation_id.
- A task_close refusal says chats never need task_close: request_complete ends a request.
- BOOT says the API reference is complete: never read the engine's scripts to work around a
  refusal.
- The API reference explains, for Cowork, one output per decision or rule when several are
  saved at once, and how a chat without hooks records, links and classifies each message (and
  that the Cowork connector of Setup 6.7.1 does it in one call, memory_note_message).

## Windows (W32)

- Saving on Windows checked every folder from the drive root at every step of a save and
  flushed some folders twice, and Windows flushes really wait for the disk. The Windows storage
  code now checks each folder once while it holds it open for the whole save (only folders it
  holds open without delete sharing, and only within one save on one thread), and drops the
  repeated flushes: per save 207 folder checks become 26 and 8 flushes become 6 (an engine JSON
  save: 361 checks become 87, 16 flushes 10), counted on a simulated Windows file system with the
  same results, files, permissions and refusals. It should speed up everyday saving and Setup's
  install check on Windows; the Windows test run measures it. The Mac is unchanged.

## With Setup 6.7.1 (the Cowork connector)

- Background chores now run in projects used only from Cowork (Cowork has no hooks to start
  them): after a call that saves, when they are due, the connector runs them in its own
  contained worker from the approved engine, after a few quiet seconds, never delaying a reply.
- A Cowork chat in a set-up project uses Project Memory without being asked: the connector's
  instructions name the set-up projects.
- memory_note_message records a message in one call instead of four.
- A Cowork search no longer needs the project, epoch and worktree values passed in: the
  connector fills them in from a fresh discover (this was meant to work since 6.6.7 but read
  the wrong fields).

Not in this release: native-host qualification, distribution signing (Mac Developer ID and
notarisation, Windows code signing), the optional Claude Code Stop hold and a Claude Code
tidy-up offer.
