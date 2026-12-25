# Project Memory 7.5.0 release candidate

7.5.0 (November 2026): the live rule watcher, every project checked at once, and a fix for the refusal after
every compaction in the Claude Code desktop app. API 2, durable schema 8, continuity schema 3 and INDEX 2 are
unchanged. Going back to 7.4.1 works as before: an older engine never reads the watcher's files and reads every
recovery ledger row this one writes. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-7.4.1.md and earlier still applies.

## The live rule watcher

- Plain Python rules in Project Memory Setup, run after each hook call, when Setup opens and when the control panel
  opens. No AI model, no network, no tokens. Rules W1 to W16, W19 and W23 (W17, W18, W20, W21 and W22 come with the
  always-on service in 7.6): checkpoint requests left unanswered, compactions with no recovery, leases that ran out,
  messages left uncaptured while a save waits, stuck background jobs, reopened requests, hooks timing out, silent,
  doing nothing or switching project, recoveries that never finished, rules dropped by a tidy-up, empty
  checkpoints, memory out of room, projects never heard from, memory that cannot save here, recovery or read-back
  failures, and chats reaching outside their project.
- Where it shows: the control panel's new Watcher tab (each flag with its evidence, a false-alarm button, the
  limits it raised with Undo, switches for the whole watcher, each project and each rule, and its log); a short
  "Memory" line on Claude Code's status line while something is amber or red; desktop notifications for reds only,
  at most one per rule per project every 6 hours and 3 a day.
- What it never does: change memory, a hook's answer or what the AI is told, block or steer the AI, answer a form,
  or enforce a permission the engine already enforces (W23 only watches and tells).
- Size problems fix themselves: the engine copes on the spot (below), and the watcher raises that project's limit
  one step (the catch-up size 256, 320, then 384 KB; the recovery must-have floor 32, 48, then 64 KB), at most 2 a day,
  never past the maximum, with Undo. At the maximum it stays red: the real cure is a new request or tidier rules.
- "Help improve Project Memory": off by default. Export makes a file of rule codes, counts and versions (never text,
  names, paths or fingerprints) that the person can read and send themselves; nothing is sent by itself.
- Its files: Setup's data folder, watch/ (flags, log, switches, limits); the project's runtime/watch-events.json and
  runtime/watch-facts.json.

## The first recovery read after a compaction is no longer refused

- The Claude Code desktop app runs no status line, so the recovery allowance after a compaction was always a
  3,000-byte guess, and the recovery card used about half of it. Every first recovery read was refused and the chat
  had to call recovery_end first. A complete recovery read with no fresh reading now has the must-have floor
  (32 KB), labelled in the ledger; past it the refusal still names its way out.
- That refusal is now recorded in the ledger. Before, it was refused there too and the reply said
  accounting_unavailable.

## Every project checked at once

- After an update, What's left offers Check all projects: Setup checks each project itself (registered, its Project
  Memory files are the verified ones, its engine answers the check message), with no chat. One real chat in any
  project of an app then ticks every project of that app whose own check passed.
- Run the check for me (optional, asked first, uses a few tokens): Setup runs that one chat per app itself through
  the app's own command line (claude -p with one turn and the small model; codex exec read-only), never with a
  bypass or skip-permission option. Success is read from the hook records, never from the reply. Codex runs it only
  once its Project Memory hooks are allowed.

## Setup polish

- The Families window lists each project with its folder in grey, folds copies and backups under "Other memories
  (n)", and shows only the buttons that fit each row.
- Error boxes say in a sentence what did not work and what to do; the technical details sit behind Show Details and
  Copy details.
- A new test checks every Setup window for names Qt itself calls (the 7.4.1 close bug's kind). It found one more,
  harmless (the Families window's children), now renamed. The cross-project read log keeps each refusal's reason.

## A correction to the notes for the AI

- Since 6.6.7 a later message classified no_request_change keeps a finished request finished; the AGENTS block,
  AGENTS-DETAILS and the API manual still said it reopens it. A revise or replace capture, or selecting the request
  again, reopens or supersedes it.

