# Project Memory 7.6.0 release candidate

7.6.0 (November 2026): the watcher runs all the time, the control panel gets a clearer map with a spacing dial,
search across every project and a look-alike finder, and Setup handles moved projects from start to finish. API 2,
durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Going back to 7.5.0 works as before: an older engine
ignores the new facts, and Go back removes the watcher's login item. Handoff stays disabled and
qualified_profiles stays empty. Everything in RELEASE-NOTES-7.5.0.md and earlier still applies.

## The watcher runs all the time
- A small background service (a login item: launchd on a Mac, the Run key on Windows) checks every project once a
  minute, also when no app is open. One copy runs at a time; it stops by itself when a newer version takes over or
  no project is left. Switch it off in the control panel's Watcher settings.
- Five more rules: the AI keeps getting refused (W17), automatic checkpoints quietly off (W18), long work stuck
  (W20), settings that could not be read or were edited outside Setup (W21), memory tools not reachable (W22). The
  silent-chat rule now covers every app, and the set-up rule counts from the real set-up time.
- Flags have fix buttons: run the waiting jobs now, retire old jobs of idle chats, open Setup at the right page.
  Each asks first and leaves a log line.
- Cowork projects are checked too, at each Cowork memory call and every minute.
- The Watcher tab shows a 24-hour strip, a weekly summary (flags, fixes, memory and backup growth) and what each
  app's memory calls cost in size.
- The first flags on real computers were checked: chat deliveries that waited for good now retire after a week,
  blocked search jobs no longer count while search by meaning is off, failures count for 7 days.

## Backups
- Old upgrade backups: the last 3 per project are kept, and every backup a journal still needs; the rest go to the
  Trash after a confirm (they can be put back until the Trash is emptied). Shown on What's left past 1 GB.

## The control panel
- The 2D map shows names, counts and a legend; the 3D map keeps clear space between the globes, their moons and
  names. A spacing dial brings the projects together or spreads them out; Standard is marked, and "Make this my
  default" keeps your own setting.
- Memories that Setup has not set up show beside the project that holds them; hover to see what they are, click to
  open Setup.
- Search every project at once, by meaning, from one box. Read-only, and never a private project.
- Look-alike and possibly clashing decisions and rules, on the Review page, from the search fingerprints the
  project already keeps.
- A memory cost meter: what the memory adds to each app's reads.

## Moving projects
- Hard-linked memory files (for example after attaching memory files to a Claude Cowork chat) are found before an
  update changes anything, named in plain words, and "Make separate copies" fixes them. The engine guard stays.
- "Forget missing projects" on the Setup tab, and "Forget" in the Families window, take a project whose folder is
  gone off Setup's list. The memory is never touched.
- A move keeps "save without asking" for Claude Code and Cowork at the new place.
- Moved a folder in Finder or File Explorer? Choose it on the Move tab: Setup finds its memory and every memory
  inside it (a parent and its children) and moves them all in after one confirm, with progress. Setup never moves a
  folder itself and nothing is deleted.
- What's left lists the copies a move set aside, with sizes, and offers them to the Trash once you have checked the
  new place. It also offers to give Codex's trust entry for the old place to the new one.
- A chat still running at the old place is told once that the project moved. The open Setup window reloads when
  its list changes. Setup's report shows the worst project's result.

## Setup fixes
- Run the check for me finds Codex inside the ChatGPT app.
- The Help menu is placed before it opens, so it never shows cut short.
- Windows checks: a cancelled run really stops.

## For the AI
- Refusals name the field or path to fix and a next step that fits (API-7.6.0, "What changed in 7.6.0").
- The managed instructions add one line: Setup's own files and `project_memory/` are changed only by Setup or the
  engine; to move, set up or forget a project, use Setup.
