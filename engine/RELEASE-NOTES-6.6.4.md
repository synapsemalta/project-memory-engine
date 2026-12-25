# Project Memory 6.6.5 release candidate

6.6.4 is the first 6.6 release built for Windows as well as macOS. It folds in the
small fixes found during live tests 12b and 13 on 6.6.3. API 2, durable schema 8,
continuity schema 3 and INDEX 2 are unchanged. Handoff stays disabled and
qualified_profiles stays empty. Everything in RELEASE-NOTES-6.6.3.md and earlier
still applies.

## Old INDEX jobs no longer wait forever

- Each chat's jobs run only after that chat's next save. A chat that captured a
  request and never saved again left its INDEX job (`projection_refresh`) queued
  for good: the QA store held 20 such jobs among 53 waiting ones, some 10 days old.
- An INDEX job has one effect: INDEX.md includes its source revision. Housekeeping
  after any save now marks INDEX jobs of any chat done once they have waited 10
  minutes and the published INDEX already includes their revision. It uses the same
  proof completion uses, under the INDEX publication guard, re-reading each job
  unchanged. Nothing is rendered or run, and attempts, claim generation and retry
  time are kept.
- Claimed jobs, jobs the published INDEX does not include, continuity deliveries
  and embeddings are never touched. The calling chat's maintenance receipt lists
  the jobs; each job's result says `covered_by_published_index` and
  `retired_by_receipt`. `housekeeping_max_jobs: 0` switches it off with the rest of
  housekeeping.

## Clearer status

- `memory_health_status` with a task reports `housekeeping.this_chat_waiting` and
  `other_chats_waiting` beside the total, and says that waiting jobs never block
  saving or completion.
- A recovery card with no usable saved next action now says "No saved next action
  (request complete or changed)" instead of "CARD INCOMPLETE", which read as a fault.

## Rules and references

- Captures and classifications carry `task_fence` while a task lease is live (in
  live test 12b the first classification was refused without it). Reads (status,
  search, resume, health) never take it.
- A later message classified `no_request_change` reopens a completed request; when
  nothing else is needed, complete it again.
- Start Claude Code in the project's top folder: a session's hooks follow the folder
  it started in.
- A Cowork read names its chat: host_session_key `cowork:` plus an ID for the chat,
  agent_id `root`.

## Setup

- Setup 6.6.4 carries the macOS and Windows engine packages.
- The Cowork connector fills in an omitted `api_version` (2) and transport
  `request_id` for discover, status, health and search, as the Codex adapter does for
  its bootstrap reads. In the Cowork check the first discover and the first search
  were refused for leaving them out. Re-import the Cowork plugin to get it.

## Known limits

- Automatic checkpoint requests still do not fire in Claude Code (planned for 6.7).
- Codex helper chats still open an empty task shell (F6); the 24-hour idle sweep
  closes them.
- Continuity deliveries of chats that never save again stay queued. They belong to
  those chats and never block anything.
- A `no_request_change` classification reopening a completed request is by design
  since 6.2; a change is planned for 6.7.
