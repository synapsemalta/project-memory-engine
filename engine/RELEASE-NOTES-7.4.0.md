# Project Memory 7.4.0 release candidate

7.4.0 (November 2026): a small release. Project Memory's notices are about memory only, and search never leaves
history out in silence. With Project Memory Setup 7.4.0, for both packages (one source). API 2, durable schema 8,
continuity schema 3 and INDEX 2 are unchanged. Going back to 7.3.0 works as before. Handoff stays disabled and
qualified_profiles stays empty. Everything in RELEASE-NOTES-7.3.0.md and earlier still applies.

## Notices are about memory only (found 3 Nov in a Codex chat)

- The notice the hooks add to each new message said "Read-only work: leave this notice pending, use read-only tools
  only (...)". It meant: if the request only reads, save nothing to memory. A Codex chat read it as a ban on every
  tool and twice refused a calendar update and an email the person had clearly asked for.
- It now says it is about Project Memory only; that a request that only reads or asks leaves it pending and saves
  nothing; that it never limits other tools and never asks the person to repeat permission they gave; and that it
  grants no new permission.
- Checkpoint requests end "This request is about Project Memory only: it grants no new permission and limits no
  other tool." instead of "No external action is authorized.".
- The AGENTS block says memory never grants or blocks work outside it, and AGENTS-DETAILS has a short section on it.
- Nothing else changed: capture, saves, guards and refusals work as before.

## History is never left out in silence (found 2 Nov)

- In a project whose always-included rules are more than one search reply can hold, the rules come as an index
  sized to the reply, and history from the checkpoint index could get no room at all, not even the short note that
  says it was left out.
- The index now keeps room for that note when it chooses how long its summaries are. When the reply is still full,
  the matching notes, the earlier requests, the lowest ranked results and then the rules given in full beyond the
  index give way until the note fits. When only the rules are left, the note comes past the budget sent, with
  data.budget_note, as the rules themselves would. Every rule is still listed.

## Also

- Setup 7.4.0: the search for other apps (OpenClaw, Cursor and others) reads Setup's own project list, named in its
  launcher, never one found through the HOME the app starts it with; an installed server refuses any other list.
- Tests: the Windows test fixes of the 7.3.0 Windows build are in the Mac package's tests too; the Windows
  quiet-child test starts Python with -B; one Setup test's timing (a notice 90 s back, not 60) no longer depends on
  how fast the machine is.

