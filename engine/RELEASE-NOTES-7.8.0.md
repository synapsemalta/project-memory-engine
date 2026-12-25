# Project Memory 7.8.0 release candidate

7.8.0 (November 2026): projects can be linked into a family by hand, installing is quicker (above all on Windows),
and a round of fixes from daily use. API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Going
back to 7.7.1 works as before. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-7.7.1.md and earlier still applies.

## Families linked by hand

- Until now a project was another project's child only when its folder sat inside the other's. A project with no
  parent can now be linked under one on its page in the control panel (the Family card: choose a parent, add a
  child, unlink). The rules are the family's own: chats read each other's memory read-only, nearest first; saving
  never crosses; a private project never shares and cannot be linked.
- Folders win. A project inside another project's folder keeps that parent and cannot be linked elsewhere; a link
  whose child later sits inside another project's folder is on hold while that lasts, and the card says so.
- A link joins two whole families, so the question asked before linking names every project on both sides that will
  read each other. Linking a project that was kept separate switches that off, and says so.
- Links live in Setup's own settings, never in a project folder. A move does not carry them: the person links again,
  and the run that sets the moved project up says so. Private and kept-separate do come along with a move.
- Unlinking two projects removes every link between them, from either project's page. Removing a project from Setup
  drops its links. `memory_family` and the family search mark a hand-made relation `"linked_by_hand": true`, and the
  memory map draws it with a chain mark.

## A quicker install

- Windows: the storage checks behind every save were repeated for each folder on the way to the memory at every
  step. They now run once per engine operation, with those folders held open so they cannot be swapped meanwhile;
  the drive, and the folders only an administrator can change, are checked once per process. Every check that
  protects the data still runs, and the file acted on is always checked. An engine save makes about a fifth of the
  Windows calls it made before, with the same results and the same refusals. A drive whose letter now leads to
  another disk is refused once, in plain words, and checked afresh.
- The check Setup runs at install is a short one: 22 tests of what can differ from one computer to another (storage,
  permissions, two programs using the memory at once, hooks and starting processes, local search) instead of all
  166. The full check runs from Diagnostics ("Run the full check") and changes nothing; a pass of one never stands in
  for the other.
- Installing no longer waits for every note to be prepared for search by meaning: it spends at most a minute on
  them, then the rest are prepared a little at a time while the project is used, or all at once with Finish now.
  Search by words works meanwhile.

## Search by meaning

- Embedding requests send `num_ctx` 2048 (was 4096), so the search model holds less memory while loaded. A note that
  fits gets the same vector as before; a record of more than about 2,000 tokens is found by meaning from its first
  2,000 or so. Stored vectors stay current.
- Diagnostics says where the search model runs (graphics card, partly, or processor) and, when an NVIDIA card is
  there but unused, why and what to do.

## Stopping Setup

- "Stop setup" (was "Pause setup") stops at a safe point and says what happened: which step it stopped after, which
  projects were finished and which were not started, and that nothing after that was changed. A stop never lands
  inside a project: the project in hand is finished first. Retry reads the list again and carries on from there.
- "Connect apps only" says what it does before it runs.

## How a chat uses memory

- Every place that explains searching shows one complete, copy-ready search request, and says that a search takes no
  `task_run_id` or `context_generation`.
- The recovery card follows `recovery_card_max_bytes` up to its top of 9,000 bytes (default 2,000; before, anything
  above 2,000 was cut back).
- A note found among the unsorted notes that the checkpoint history also holds is marked `"also_in_history": true`,
  and history says that it leaves out what is already shown.
- `recovery_end` also closes a recovery whose request is already complete or paused, or a task with no selected
  request, and a refused end names the exact next call. A lease refused for the wrong `task_id` names the right one.

## Setup and the control panel

- Setup's window opens wide enough for its table and buttons and remembers the size chosen; the button row wraps on
  a small screen.
- Every button shows that it worked ("Copied", "Saved to ...", "Opened in Finder" or "File Explorer"), or says
  plainly when nothing needed doing.
- The Families window explains itself: families come from folders inside folders or from links made by hand; old
  copies and backups are listed apart, folded away, with what Retire does.
- Memory map: the music volume slider stays open while the pointer travels to it; "Fit" and "All projects" say what
  they do, and say so when nothing would change; orbit lines are whole in 3D; a quiet line explains a project with
  few trails (memories saved before chats were recorded have none); a soft pulse when a memory is saved again and a
  faint flicker when a chat saves a checkpoint, both silent with music off and still with reduced motion.
- A moved project keeps "save without asking" only when it really moved: a copy of a project that still works at
  its old folder starts with saving as it is at the new place.

