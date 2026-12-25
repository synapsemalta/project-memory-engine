# Project Memory 7.2.0 release candidate

7.2.0 (2 Nov 2026): every checkpoint can be found (the memory bank, phase 1), the Claude Code hook acts only
inside Claude Code, and Project Memory Setup can give other AI apps a search that can never save. With
Project Memory Setup 7.2.0, for both packages (one source). It includes 7.1.1 (Setup keeps Claude Code's chat
logs for a year). API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Going back to 7.1.1
or 7.1.0 works as before (the index file is left unused there and catches up after updating to 7.2 again).
Handoff stays disabled and qualified_profiles stays empty. Everything in RELEASE-NOTES-7.1.1.md and earlier
still applies.

## Engine: checkpoint search

- Until now search reached checkpoint notes only through the notes tier: the newest 200 checkpoints, three
  of their fields, by keywords. Everything older could not be found. 7.2 keeps an index of every
  checkpoint's text and searches it on every `search_memory` (not on the direct route), as the
  `checkpoint_history` tier (`authority: history`): by words (SQLite full-text search, every word first and
  then any word) and by meaning (the project's own search model), ranked together. Each item says its
  kind, date, task, app and checkpoint; the tier says how far back it reached. API-7.2.0.md has the shape.
- Permanent memory first: `required` and `relevant` are unchanged and come first. When the response budget
  is tight, the earlier requests and the matching notes give way first, down to room for history's first 2
  results; notes shown only because nothing matched come after history; then history's own results are
  trimmed. A history that does not fit in full says so: `omitted_for_size`, `retry_with` (the budget at
  which nothing is trimmed) and, when none of its results fit, `left_out`. Texts the reply gives as matching
  notes are left out of history; a note trimmed for size can still come as history.
- What is indexed: every text field of a checkpoint (your constraints, completed steps, evidence, the
  objective, what it was working on, the next step, open questions, hunches, notes, test state), never IDs or
  paths, at most 4,000 characters per text (2,000 of them embedded). A text repeated across checkpoints is
  stored once, with its first and last dates and how many checkpoints held it.
- Its own file per project, `runtime/checkpoint-index.sqlite` (owner-only permissions), beside the continuity
  store and never inside it: rebuilt from the checkpoints when it is missing, damaged or from another project
  or store epoch, and left out of backups, update copies and Move (it is rebuilt there). Writes only by the
  background chores; searches open it read-only.
- Built by the background chores, a few seconds at a time (a 4-second step at most), newest first, so recent
  checkpoints are searchable first and a chat never waits for it. A step with nothing new does almost
  nothing. Checkpoints the store no longer holds leave the index at the next step and are never shown
  meanwhile (each result is checked against the store).
- Meaning: a text's meaning is stored at 1 byte per number (1 KB per text with the 0.6B model instead of
  4 KB) and added only while the project's search model is already loaded, so the chores never load a model
  or slow the computer; checkpoint text is sent only to a search service on this computer. A changed model
  gets its own entries and the old model's are removed.
- The 90-day clean-up of dead-end checkpoints also removes them from the index and says how many.
- Settings: `continuity.search_history_max_items` (default 6, 0 to 20, 0 = off) and
  `continuity.checkpoint_search_enabled` (default true).
- Status: the health report and `health_status` have a "Checkpoint search" line (for example "all 1,824
  checkpoints (from 20 Aug 2026), by words; ... Its index takes 4.7 MB."), the control panel's project page
  shows the same, and the background status gains a `checkpoint_search` step (counts and milliseconds only).

## Engine: the Claude Code hook acts only inside Claude Code

- Other apps can run Claude Code's hooks (Cursor reads them). A hook call made as Claude Code whose event is
  not Claude Code's own now records nothing and prints nothing (outcome `not_claude_code`): another app's
  fields (cursor_version, conversation_id, generation_id, workspace_roots, hookEventName, sessionId,
  workspaceRoot), no session_id, a hook_event_name not in Claude Code's PascalCase form, or a transcript_path
  that is not a .jsonl inside a `.claude/projects` folder (or CLAUDE_CONFIG_DIR's projects). Environment
  variables do not decide it (a terminal's are inherited, and Cursor sets CLAUDE_PROJECT_DIR too). Tested
  with the event shapes of Claude Code, Cursor, GitHub Copilot CLI, Grok Build, Devin and Codex.

## Setup

- "Let your other AI apps search this memory (read-only)" on the first page (shown when Setup finds an app it
  can add it to, ticked by default): Setup adds Project Memory search, an MCP server, to OpenClaw (through
  `openclaw mcp set`), Cursor, GitHub Copilot CLI, Gemini CLI and Factory Droid (their MCP settings files), for
  every project set up on that computer. It has two tools, memory_projects and memory_search, and admits
  only discover and search_memory: anything that could save is refused in the server and again in its
  isolated worker, and it never passes on a saving grant. It runs on the Cowork connector's verified engine
  copies and isolated worker. What's left: "Other AI apps can search memory" with Add to the apps found,
  Copy settings for another app (the entry to paste into any app with MCP support) and Remove. Setup only
  ever changes its own entry: a settings file that is not valid JSON or an entry by the same name that is not
  Setup's is left alone (and said so); a backup comes first. Uninstalling the last project removes it.
- Setup's hook dispatcher checks Claude Code's event shape before starting the engine (as above).
- Includes 7.1.1's "Keep Claude Code's chat logs for a year".

## Measured

- Recall test on a copy of a real project (1,824 checkpoints over ten weeks, 72 questions whose answers are
  known checkpoint texts; answers older than the notes tier's reach in most of them), by words only: found in
  the top 10 25% of the time with today's search, 83% with 7.2's (older than today's reach: 0% against 79%;
  within it: 90% against 95%; asked in other words: 6% against 31%). The text index took about a second to
  build for 1,824 checkpoints (7,418 distinct texts; 0.83 and 1.1 s in two runs) and 4.7 MB; a search by
  words takes about 10 ms there (10.0 and 10.6 ms). History's share of a search reply there: about 2.5 KB
  (6 results, about 600 tokens), never more than 4.2 KB (about 1,050 tokens).
- The sample-project check (6.7.5 to 7.1.1 to 7.2.0 and back, on a sample project with twelve
  always-included rules) found that a 16,000-byte search there had no room left for history at all, and
  said nothing. Fixed before delivery as above: the same searches now carry history's first 2 results and
  the budget that shows the rest.

## Independent review (before delivery)

A reviewer who had not seen the work read the new code against what 7.2 promises. Fixed:

- When a project's background chores cannot run (switched off in its settings, jobs off, an offline copy),
  search, status and the control panel said "being prepared" for ever. They now say why it cannot be
  prepared (`state: blocked`). Read-only connections (Cowork without its saving grant, other apps'
  search) never start the chores; the note says the chores run while an app saves in the project.
- Setup's update put back an app's settings folder or an entry the person had removed. Install / update
  now refreshes only the entries that are still exactly Setup's; an app that is gone, or an entry the
  person removed or changed, is left as it is and no longer tracked. Setup never creates an app's folder.
- OpenClaw: a server of the same name that is not Setup's is now left alone on update and on removal.
- A failed add (the file changed meanwhile, a write error) left Setup's record behind; it is now put back
  as it was, with no stray backup.
- An app's settings file keeps its form (indentation, one line, byte-order mark, permissions), and removal
  puts it back byte for byte when nothing else changed. `"mcpServers": null` no longer fails the run, and
  no single app's error can.
- A search could lose its history results if the clean-up changed the index between two reads: one read
  transaction now.
- Read-only opening on Windows used a file URI with a host part for long (\\?\) and network paths, which
  SQLite refuses: now the form the engine uses for its own stores.
- The model is asked whether it is still loaded right before every batch, so the chores do not start a
  load when it was unloaded meanwhile.
- Removing texts used a full scan per text (an index on the vectors' text now), and removal is bounded in
  time like the rest of a step.
- One checkpoint that could not be indexed (an old NaN, an odd field) made every step fail on the same
  batch: it is now recorded and passed over. A text the model cannot embed is skipped, not asked forever.
- Status and the panel now ignore an index of another store until the chores start it again, and a
  result's `checkpoints` counts distinct checkpoints.
- The search connector's project list no longer hides every project when one folder cannot be admitted
  (it is left out and counted).

## Tests

- release-tests/test_v720_checkpoint_search.py (30): every field found beyond the notes' reach, repeated
  text stored once, newest first in steps, meaning at 1 byte per number, no model load and no checkpoint
  text to another computer, gone checkpoints never shown, a damaged or foreign index started again, switched
  off, a tight budget, backups and Move, status and the panel, the real 90-day clean-up, the review's
  fixes (an odd checkpoint, one read state while the clean-up changes it, Windows path forms, the model
  unloaded meanwhile, a text the model cannot embed, bounded removal, chores off said plainly, another
  store's index, distinct checkpoints), and history's room in a full reply (its first 2 results kept when
  notes compete, a note trimmed for size still found as history, at most 2 results from one checkpoint, a
  history with no room saying how many matched and the budget that shows them).
- release-tests/test_v720_claude_code_identity.py (8): Claude Code's own events still work (also with a
  moved settings folder); the shapes of Cursor, GitHub Copilot CLI, Grok Build, Devin and Codex, a missing
  session_id, a camelCase event and a transcript elsewhere are ignored before any project is read, and the
  rule is the same as Setup's dispatcher.
- Setup: tests/test_search_server_720.py (19), tests/test_search_connector_720.py (18),
  tests/test_host_identity_720.py (5). The tests that run the connector's worker need a native macOS or
  Windows host, like the Cowork connector's.
