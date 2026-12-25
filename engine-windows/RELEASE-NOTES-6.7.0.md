# Project Memory 6.7.0 release candidate

6.7.0 makes saving dependable: a message sent while the agent works (a steer), a quick reply
that was never recorded, a busy or slow computer and a hook the app stopped can no longer leave
a chat unable to save, important messages get their own checkpoint, ordinary work is saved even
by a model that never records messages by itself, and the tidy-up chores of quiet projects run
by themselves. For both packages (one source). API 2, durable schema 8, continuity schema 3 and
INDEX 2 are unchanged. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-6.6.7.md and earlier still applies. (6.6.8 and 6.6.9 were test builds only; this
release contains everything in them.)

## Windows build 2 (25 October 2026)

Windows only; the macOS package is unchanged. Found when 6.6.6 was installed on a Windows 11 PC.

- The storage check now says why it refused, where and what to do (W23). A folder straight
  under C:\ (C:\Projects, C:\Websites) inherits write access for "Authenticated Users", which
  used to show only "Unable to verify local storage: WindowsStorageError". The check itself is
  unchanged: other accounts must not be able to replace or delete the notebook.
- Codex's Windows sandbox gives its own accounts (CodexSandboxUsers, CodexSandboxOffline,
  CodexSandboxOnline) and its per-workspace capability SIDs (the "Account Unknown" entries,
  listed in CODEX_HOME\cap_sid) write access to the projects it works in (W25). They are
  accepted on the folders above the notebook, never on Project Memory's own private files,
  and Setup names them on the project's line.
- The notebook folder is created private on Windows, and an existing notebook folder of ours
  that only inherited wider access (from Codex's sandbox or C:\ defaults) is made private
  again, exactly as if Project Memory had created it (W25b). A grant someone added on purpose
  is never removed; the check still refuses it.

## Found in the live tests and fixed in 6.7.0

- Claude Code: a message sent while the agent was working could be dropped. Claude Code gives
  every message of a running turn the same prompt ID, and Project Memory took that ID as the
  message's own, so the second message looked like a repeat of the first and was never
  recorded (seen live with Opus and Sonnet). Each message now gets its own record; the prompt
  ID stays the turn's ID. The steer is then marked important and gets its own checkpoint.
- A model that never records messages by itself (Sonnet at medium effort in Claude Code) never
  had its ordinary work saved: a checkpoint request needs a recorded request, and none existed.
  When the work has grown past the checkpoint interval and nothing is recorded yet, the next
  tool event or the turn's end now asks it to record the waiting messages first ("PROJECT
  MEMORY CAPTURE NEEDED: this chat has unsaved work"); the checkpoint request follows on the
  recording's own tool event. Asked at most twice until the next recording, with the same
  pause after a save as any checkpoint request.
- Recommended: the best results come with Opus at medium effort or higher, or Sonnet at extra
  high effort. Other settings are supported; they lean more on the hook reminders above.

## Waiting messages never stop saving

- Every message a hook records now names the chat's previous message (its predecessor), so
  several waiting messages (a quick reply the agent answered without recording, a steer sent
  while it worked, a new message after an interrupt) are captured together in the order they
  were sent. Before, two or more waiting messages were refused (INPUT_ORDER_AMBIGUOUS) until a
  person confirmed their order, and every later save in that chat stopped.
- When the order cannot be proven (messages recorded by 6.6.7 or earlier, or while the store
  could not be read), saving goes on in arrival order and the capture says so
  (`order_basis` `arrival_inferred`, `order_flagged`, `order_note`). A person's explicit order
  decides (flagged when it contradicts a recorded link). One message is never flagged.
  Messages link only within one task run and store epoch.
- The prompt hook writes the message's own notice file before anything else touches the store,
  as 6.6.7 did, and reads the chat's newest message for at most a quarter of a second. A busy or
  slow store can delay importing a message, never lose it.
- Notice files written but never imported (the store was busy, or the hook was stopped) are
  imported by the chat's next prompt, `request_status` or `request_capture`, oldest first, at
  most 8 per call and only while time is left for the call's own work. Before, they blocked the
  chat until someone repaired them.
- More than 64 waiting messages: status and capture page the oldest 64 (classify them with
  `no_request_change` and `classify_subset`), instead of a permanent refusal.
- A message recorded without its task still fails closed, but the refusal names the exact
  `notice_bind` call and carries the event IDs and envelope hashes it needs.
- The prompt hook says how many earlier messages of this chat also wait, and, when the
  previous prompt's hook timed out or was stopped by the app (6.6.8 Setup keeps those
  outcomes), that the previous message was probably not recorded.

## Important messages get their own checkpoint

- A message with an importance cue in the person's own words (this is important, remember
  this, a decision, from now on, a milestone) or one that arrives while the agent is still
  working (a steer, or a redirect after an interrupt) gets its own checkpoint request at once,
  even straight after another checkpoint: no cooldown, growth or baseline wait. It is settled
  only by a save that includes that message. At most 6 per hour
  (`continuity.priority_checkpoint_max_per_hour`; `priority_checkpoint_enabled: false` turns it
  off). Questions are never cues. The cue is a closed code; no words of the message are kept.
- A newer important message while one is open moves it forward and is asked for again at once;
  an older request that ran out of deliveries is overtaken.
- It does not depend on the agent capturing by itself (found in the live test: a model that
  left every message uncaptured never got the request): the prompt hook says the message is
  marked, and while nothing is captured the next tool event and the turn's Stop ask once each
  to capture it first ("PROJECT MEMORY CAPTURE NEEDED"); the checkpoint request follows the
  capture.
- A message sent after the stop button counts as sent while the agent was working, also when the
  stopped turn had not finished a tool call yet.

## Automatic checkpoints keep up

- A turn whose input changed after its first tool call (a steer, or a capture after reading
  files first) can still end in one checkpoint continuation (Codex).
- A request that ran out of deliveries is overtaken by any later verified checkpoint. Before, it
  held every later automatic request for that chat back for good.
- The growth baseline after a save is the reading that came with the save. Before, the next
  reading was used and up to a whole long reply could drop out of the next count.
- Each checkpoint request starts with one plain line for the person, for example "Project
  Memory: saving a checkpoint now, because this message matters."

## Background chores run by themselves

- Quiet projects piled up waiting jobs (INDEX updates, continuity updates for other chats,
  search vectors: 498 in one project), because only the owning chat's next save ran them. After
  a hook (prompt, session start, reply finished) or a tool call, Project Memory now starts at
  most one short, low-priority background run per project and interval
  (`continuity.background_interval_seconds`, 120), detached so the hook never waits for it. It
  takes the store-wide tidy-up, expired claims of stopped workers, one INDEX update, up to 4
  continuity updates of chats idle for two minutes with no waiting input, and up to 8 search
  vectors while the search model is already loaded (it never starts the model for these). It
  never spends a job's last attempt, stops at the first busy store, and records counts and times
  only in `project_memory/runtime/background/status.json`. `continuity.background_chores_enabled:
  false` (or `PROJECT_MEMORY_BACKGROUND=0`) turns it off.
- The store-wide tidy-up after saves runs at most once per 10 minutes per project
  (`continuity.housekeeping_sweep_minutes`; 0 = after every save, as before). Saves are about
  36 ms faster again.
- Automatic shells closed by a context reset are closed when idle; continuity updates for an
  older context generation are retired; a claim left by a stopped worker is taken over once it
  has expired.
- `health_status` says when the background chores last ran and what they did.

## Search by meaning

- A search model switch, or a fill of search vectors, that Project Memory Setup could not finish
  (closed, stopped or out of time) is finished by the background chores while the project is in
  use, a little at a time; the project keeps its current model until all its notes are ready,
  then switches exactly as Setup does. Setup leaves `runtime/background/search-vectors-plan.json`
  (model names, counts and times only). On a computer without memory for both models at once
  the switch waits for Setup.
- Notes whose own search vector job gave up while the model was not running get their vector
  later, while the model is loaded anyway.

## Smaller fixes

- A clean-up error after a committed save no longer turns it into a reported failure; it is
  reported on its own (`FOLLOW_UP_FAILED`, `commit_state` committed).
- The tidy-up guide's first step says `memory_consolidation_queue` needs the current
  `active_request_ref`.
- Codex session starts of kind `clear` and `fork` are accepted (6.6.7 answered them with a false
  "RECOVERY REQUIRED ... unsupported").
- A busy store's refusal says to retry the same call with the same `operation_id` in a moment
  (`retry_same_operation_shortly`).
- The hook front door writes a small outcome record for Project Memory Setup's dispatcher (closed
  codes only, never content), so Setup can say when each project last recorded a message.
- Claude Code's project connection is named `project-memory` (was `project-memory-621`);
  Project Memory Setup gives the person's approvals for the old name to the new one.
- The API manual says which capture mode a steer takes and which fields `memory_request_status`
  accepts (agents in the live test read engine source to find out), and the instructions say
  Cowork (a virtual machine) uses only the Project Memory connector, never the local helper.

## Measured

- Reliability simulator (the real engine, no AI, throwaway stores, deterministic timelines):
  see the 6.6.8 benchmark report for the 50-run results per scenario on 6.6.7 and 6.6.8.
