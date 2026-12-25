# Project Memory 6.7.5 release candidate

6.7.5 lets a project's memory move to another computer (28 Oct 2026). Until now a project's memory
worked only on the computer and in the folder where it was set up: a copied folder refused to save,
and there was no way to carry a memory over. From 6.7.5, Project Memory Setup has a Move tab: Move
out on the old computer, carry one file, Move in on the new one. Mac to Windows and back included.
With Project Memory Setup 6.7.5, which also keeps the results page of its last run after it is
closed. For both packages (one source).
API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged, so any 6.x project updates
straight to 6.7.5. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-6.7.4.md and earlier still applies.

## Move out, carry one file, Move in

- Move out (Setup, with the project's apps closed) marks both stores moved-out in one reservation of
  each, so no write lands in between, revokes the open mutation contexts and writes the move file:
  `<project>, moved out <date>.pmmove`. It is an ordinary zip: both stores, the migration record,
  the project's `config.yaml`, a read-me and `MOVE-MANIFEST.json`, which lists every part's SHA-256
  and size and carries its own seal (the SHA-256 of the manifest). The seal proves the file is
  complete and unchanged; it is not a signature.
- After Move out the memory there is read-only: every write is refused with `MOVED_OUT`; discover,
  search and the other reads work. The prompt hook tells the agent PROJECT MEMORY MOVED OUT and
  records nothing (outcome `moved_out`). Make the file again writes a new move file from the frozen
  stores; Undo the move makes the memory save there again, after Setup's warning.
- Move in checks the seal and every part, unpacks into a private folder beside `project_memory`,
  checks the stores again (SQLite integrity, the 8/3 schema, project and epoch pair, migration
  record) and gives the memory its new identity: this folder, this computer and a new store epoch.
  As a restore does, it revokes every mutation context, marks task runs `restored_unbound` (their
  request is captured again), keeps request bindings as history only, fences task leases and
  cancels unfinished jobs of the old epoch. Worktrees inside the project follow it to the new folder,
  Mac and Windows paths alike; ones outside it are set inactive. Only then is the folder renamed to
  `project_memory`; a `project_memory` already there is renamed aside, never deleted. A move in that
  stops after its memory was ready finishes on the next try. Setup then sets the project up with
  this computer's apps, as Install / update does.
- Use this copy here does the same from a copy already in the folder (the old computer is gone, or
  the folder was renamed or moved on this computer), after Setup's warning.

## A copy never saves as if nothing happened

- A memory copied from another folder was already refused (`SCOPE_MISMATCH`); the refusal now says in
  plain words what happened and that Move in fixes it (`error.details.reason: "memory_copied"`).
- From 6.7.5 a store also records the computer it lives on (`pm_store_host`: a salted hash of the
  computer's own ID, never the ID). Setup records it after an install or update; Move in records the
  new computer. A memory in the same folder on another computer (a cloned disk or a migrated Mac)
  refuses writes with `SCOPE_MISMATCH`, `reason: "memory_from_another_computer"`. When a computer's
  ID cannot be read (a sandbox may refuse it) the check is skipped; a memory without a recorded
  computer (before its first 6.7.5 update) keeps saving.
- `memory_discover` reports `data.memory_location` (`here`, `moved_out`, `copied` or
  `other_computer`). The folder and the computer are asked before Move out's note: the whole
  project folder copied to the new computer after Move out is a copy there (Move in), never "moved
  out" with Undo the move, which only the computer it was moved out from can do.
- The prompt hook in a copy that was never moved in records nothing either and tells the agent
  PROJECT MEMORY COPY (outcome `copied`) or PROJECT MEMORY FROM ANOTHER COMPUTER (outcome
  `other_computer`), with the fix: Move in on Setup's Move tab. It reads small files only: the
  migration record's store path, `runtime/computer.json` (the computer, written by Setup and Move in)
  and Move out's note, which now names the computer too.
- Setup: after a Move in, the project's own Claude Code connection from the old folder (a copied
  `.mcp.json`) is pointed at the new folder instead of being refused as a conflict; any other
  connection under Project Memory's name still needs review, as before.

## Not changed

- Sharing one memory between two computers at the same time: still not possible (it needs a shared
  server and breaks the "stays on your computer" promise).
- No Migration Assistant or disk-clone route: Move out and Move in are the one supported way.
- The project's own files are not in the move file; they are copied over as usual.
