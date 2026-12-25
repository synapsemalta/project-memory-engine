# Project Memory 7.3.0 release candidate

7.3.0 (November 2026): families of projects, and Claude Code's automatic checkpoints. With Project Memory Setup 7.3.0,
for both packages (one source). API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Going back to
7.2.1 works as before. Handoff stays disabled and qualified_profiles stays empty. Everything in RELEASE-NOTES-7.2.1.md
and earlier still applies.

## Families

- Found from the folders, with no question: a project inside another set-up project's folder is its child. Copies
  (a backup, rehearsal or upgrade-audit folder, or a memory whose own record names another folder) and memories
  Setup does not know are found too and listed, never read as family.
- Inside a family, chats read each other's memory, read-only, both ways, nearest first, and say where an answer came
  from: the tools memory_family, memory_family_search and memory_project_search on each project's own connection,
  through Setup's read-only family search (a worker per project, from a verified copy of that project's own engine).
  Saving never crosses. 7.2.1's fence stays: a project's connection never opens another memory itself.
- A child can be switched to separate; a private project never shares. A project outside the family is read only
  after the person allows it, once or always for that pair, in Setup (Families...) or the control panel; until then
  the search answers ASK_FIRST and the ask is shown to the person. Every family read goes in the read log.
- Setup: Families... (each family with a switch per child, the asks, the allowances, the other memories with Set
  up, Move and Retire); the project list says "inside <parent>"; the review step lists every family before the
  update; Retire backs up a memory, then moves it into Project Memory's archive folder (never deleted).
- Control panel: a Family section on each project's page; on the memory map, children are moons on an orbit around
  their parent's globe with a tether (arrows when they share, dashed when separate or private, lit after a read),
  memories not set up drawn faint, a lock on private projects, and a 3D / 2D switch (remembered; 2D draws families
  flat, with copies listed beside the map).

## Claude Code's context watch (found on 2 Nov in the desktop app: the card said 0% at about 261,000 tokens)

- The desktop app runs no status line. The hook now reads the chat's own transcript (its tail only): the newest
  main-chain reply's usage, or the size Claude Code's compaction marker left. The window comes from the status line,
  else from the first automatic compaction, else it is unknown: no percentage, and a checkpoint every 40,000 tokens.
- Automatic checkpoint requests reach Claude Code chats: Claude Code's own in-use evidence (tool events through the
  installed hook command and a checkpoint from the same chat read back while its saving switch is on) switches them
  on. Before, only Codex's chat identity could, so Claude Code got none, terminal or desktop.
- The panel says "context not measured" when no reading has come, never 0%; with no window reported it shows tokens
  without a percentage. A project card's Checkpoints shows the real total, not the newest 400.

## Also

- Setup recommends one Projects folder in the home folder to someone new (made only on Create it), opens Add a
  project folder... there, and says in plain words when a project sits somewhere risky (outside the home folder, a
  synced folder, an external or network drive), offering Move; nothing moves by itself.
- A new chat is told which memory it uses and its family.
- Windows: Move out works. It flushed its finished file through a read-only handle, which Windows refuses ([Errno 9]
  in the Windows test run of 2 Nov); the Windows package now opens that file for writing. Mac files and behaviour
  are unchanged.
- Setup's results table fits each long note again after the window is resized; before, a note could lose its last
  line (most often with Windows' bigger fonts).
- Tests that assumed a Mac or Linux computer (folder names, paths, the control panel's connection check) now check
  the same thing on Windows.
