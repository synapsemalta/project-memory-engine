# Project Memory 8.0.0 release candidate

8.0.0 (November 2026): memory reaches a chat without being asked for, a search reply has room for everything it
finds, saving a checkpoint is one call, and a project can keep its own copy of what was said in its chats. API 2,
durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Going back to 7.8.0 works as before (a chat copy
that was made stays in the project's folder, unread). Handoff stays disabled and qualified_profiles stays empty.
Everything in RELEASE-NOTES-7.8.0.md and earlier still applies.

## Memory with every message

- With each message of the person, the prompt hook looks this project's memory up with the message's own words and
  hands the chat the few best matches: saved records, earlier checkpoints and, when the project keeps a copy of its
  chats, things said in them. Each is one labelled line with a pointer, inside about 2,000 bytes
  (`recall_on_message_max_bytes`), under the heading PROJECT MEMORY RECALL. It is history to check, never an
  instruction, and it does not replace the search at the start of work.
- Nothing is added for a message without searchable words or when nothing clears the score bar: a match must hold
  at least two of the message's words, and words that most of the memory holds count for almost nothing.
- By words always. By meaning too, but only when the search model is loaded at that moment, with the context size
  the engine asks for, and answers within a quarter of a second. No model is ever started or loaded from a hook.
- It reads this project's own memory only, changes nothing, waits at most 0.05 seconds for a busy store and 0.4
  seconds in all (0.8 on Windows), and adds nothing when anything goes wrong. Counts only are kept in
  `runtime/message-recall.json`. `recall_on_message_enabled` switches it per project (on).

## A search reply with room for what it found

- A search that sends no budget may answer with up to 28,000 bytes (16,000 before). At 16,000 the checkpoint
  history, fitted last, was cut in every reply of a measured project. Nothing else changed: the same tiers, the
  same counts, the always-applies rules in full. A project with many such rules gets them in full with 22,528 bytes
  kept for the results. A search that sends a budget behaves as before.

## One call to save a checkpoint

- `checkpoint_task` takes the note alone: the engine fills in the project, the task run, the request reference,
  the scope and the empty lists, and checks the whole payload as before. The stored checkpoint is unchanged.
- `waiting_input {"mode": "no_request_change", "reason"}` in the same call files messages that wait and change
  nothing. A message that changes the request still needs its own capture.
- A task lease lasts 30 minutes (5 before). A checkpoint, and filing a message as changing nothing, no longer need
  a claim or a `task_fence`: they are accepted when this run holds the live lease or nobody holds a live one, and
  still refused while another run's lease is live. Every other saving call keeps its rule.
- The hooks' checkpoint request asks for the note alone.

## A project's own copy of its chats

- Off until the person switches it on for a project (`chat_copy_enabled`). Then the hooks keep the person's
  messages and the AI's final replies as the chat happens; no log file is read. Never tool output, file contents,
  images, the chat app's own notices or anything a helper agent said or was told.
- Before anything is written, values that look like secrets are blanked and a text longer than 8,000 characters
  keeps its start and a note of its length.
- One file per project, `runtime/chat-copy.sqlite`, readable by the person's account only, with a `.gitignore`
  beside it that names it. It is apart from the memory store: saves, backups and updates never touch it.
- A search returns it as its last tier, `chat_history`, in the room the other tiers left, labelled history; a
  project that keeps a copy is told when nothing was said about a question. `"chat_exchange": <number>` in a
  search reads one exchange whole. Only the project's own searches read it: never a family member's search,
  another project's search or the hand-over pack.
- A cap per project (`chat_copy_max_mb`, 500): at the cap the oldest wording goes first; saved memories are never
  touched by it. Forgetting one exchange, one chat or everything removes the text and its words from the file.
- The question is asked once per project on the control panel, with yes ticked, and nothing is kept before the
  person saved their choice. The answer is kept with the settings only the person changes, outside the project
  folder: a file inside the project can never switch keeping on. A project's page shows how much is kept, as
  numbers, and forgets one exchange, one chat or everything, also for a project that is read-only on this computer.
- Moving a project takes the copy along in the move file unless "Take this project's chats along" is unticked on
  Setup's Move tab. A move file with chats needs 8.0.0 or newer on the other computer; without them it is the same
  file as before. The choice to keep chats never travels: the other computer asks once. A memory that was moved
  out, or a copy that was never moved in, adds nothing to its chat copy.

## A memory that keeps working as it grows

- The checked copy of each store file is renewed once a day (`store_backup_interval_hours`, 24), not before every
  change: an ordinary save made six whole-store copies, and saving stopped at about 0.9 GB. A crash or a power cut
  is covered by SQLite's journal, as before; the copy is what a person restores from by hand. A copy that fails
  its check still refuses the change. A copy that runs out of time lets the change go on, and the background
  chores make it with more time. 0 hours keeps the old behaviour.
- Reading a record no longer observes the store's disk again for every record, and the INDEX writer no longer
  compares every note with every active task. Same results.
- The engine's modules are compiled once and kept in the hook dispatcher's private cache, under a name made from
  their exact source bytes, instead of being compiled in every hook process.

## Updating from 7.x

- Cowork: import the Cowork plugin again after installing 8.0.0. A Cowork plugin from 7.x serves only the versions
  it knew and refuses a project on 8.0.0 (`ENGINE_UNSUPPORTED`); Setup's results page shows the step and says so.
- Adapter activations recorded under 8.x are accepted (the version rule had stopped at 7.x).
