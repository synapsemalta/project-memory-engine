# Project Memory 7.1.0 release candidate

7.1.0 (1 Nov 2026) brings the calmer control panel to real projects, one small engine fix, one engine
change behind the scenes and one Setup fix. With Project Memory Setup 7.1.0. For both packages (one source). API 2, durable schema 8,
continuity schema 3 and INDEX 2 are unchanged, and nothing changes for chats. Going back to 7.0.2
works as before. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-7.0.2.md and earlier still applies.

## The control panel (in Project Memory Setup)

- Your projects: one card per project with its state (working, idle or why it is read-only), its
  memory at a glance (permanent memories, checkpoints, and a ring for the share of the 64 KB that
  always applies), and one main button: Review when something waits for the person's OK. The rest is
  in the card's menu (the Memory map, its log, its settings, copying the folder path).
- History is a button (or H) on the pages; a project's History opens in a window: memories saved per
  day, every moment by day with filters by kind, replay on the timeline, the full log.
- Projects always leads back to every project.
- A project's page starts with the same card and its settings: the catch-up size changes there through
  the same checks as Controls (revision and the values shown; a change made elsewhere meanwhile is
  refused and shown). Whether Cowork and Claude Code may save without asking is shown; it changes in
  Setup only.
- A project that cannot change here says why; a project whose folder is gone shows that instead of
  empty counts.

## Engine

- E6 (hook events): Setup's own hooks register fewer events than the plugins' manifests (Claude Code 5
  of 8, Codex 6 of 7). Setup now passes the events it registered, and the hook keeps only those in its
  own list. Nothing you see changes: found while checking 7.1.0, on today's projects (durable schema 8)
  no status shows that list, because the legacy read-outs that printed it now answer with the API's
  status. The same holds for 7.0.2's E2; its notes said status lists the events, which was true only of
  those older read-outs. Showing the list again (in the control panel or the health report) is a
  possible later step.
- E7 (search right after a capture): the captured request's summary embedding runs first in quick
  housekeeping. On a busy machine the INDEX and continuity jobs used to take the time first.

## Setup

- An update no longer waits on a process that has exited but was not yet collected by its parent (a
  zombie): its command line cannot be read, which Setup took as an unknown helper still running.

## Tests

- The 16 checks that need the exact 6.2.0 checkpoint-04 engine sources (gone) also run against a
  clearly labelled stand-in old writer: today's engine in its own process with the two checks
  checkpoint 04 lacked put back. The originals keep their names and still skip without the sources.
- The U10 concurrency matrix writes its report to a temporary folder unless PM_M3_U10_REPORT names one.
