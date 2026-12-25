# Project Memory 7.7.0 release candidate

7.7.0 (November 2026): long chats keep saving, searches carry the always-applies rules by reference and size
themselves to the chat, Claude Code's own notices no longer count as the person's messages, OpenClaw joins as a full
app, and the control panel gets a navigating, star-lit memory map, a hand-over pack and a desktop icon. API 2, durable
schema 8, continuity schema 3 and INDEX 2 are unchanged. Going back to 7.6.0 works as before: an older engine ignores
the new facts, and Go back removes the desktop icon and the OpenClaw connection. Handoff stays disabled and
qualified_profiles stays empty. Everything in RELEASE-NOTES-7.6.0.md and earlier still applies.

## Long chats keep saving

A chat that kept revising one request for days could grow it until the request status no longer fitted its reply
size (65,536 bytes). The status then refused, suggested a bigger budget that it refuses as well, and the refusal was
reported as a vague recovery problem, so the chat could capture nothing more and saved nothing again.

- `memory_request_status` never refuses for size. The waiting input (event IDs, set hash, revisions) and every
  request's reference always come first; the request list is cut short with `has_more` and `data.request_list`
  (how many were listed, how many in full, the size the whole list would need).
- The completion check inside a status can no longer fail the status: it reports `completion_state: unverified` and
  `data.completion_check` instead.
- A suggested retry budget never exceeds what its own operation accepts (65,536 bytes for status, capture and
  select). When nothing fits, the refusal says so and points to a new request.
- A refusal of a request's own shape or scope keeps its own code, message, next step and details. The recovery
  wording appears only while a recovery is really open.
- `new_request_hint` (in a status, in a revise capture and in the prompt hook's notice) suggests a new request (mode
  `additional`) once a request has been revised many times or has grown large.
- After a compaction in the Claude Code desktop app, the first memory call could fail with only "cause:
  RuntimeError". The cause (a refusal for waiting input was sized against a very small recovery allowance) is fixed:
  the call now answers `REQUEST_CAPTURE_PENDING` with its next step, and any delivery failure left names its reason.

## Claude Code's own notices are not the person's messages

Claude Code hands its own notices to the prompt hook as if the person had typed them: a background task that
finished, a monitor event, a report from a helper agent or a message from another agent. Each became a waiting
input marked important with a priority checkpoint request. A prompt made only of such notices is now recognised: no
input notice, no task binding, no priority checkpoint; it is counted as a host notice that changes no request
(hook outcome `prompt_host_notice`, kept in its own ring so Setup's message counts and the watcher ignore it). Any
prompt that also holds the person's own words is still treated as theirs.

## Searches: the rules by reference, sized to the chat

- The thin rulebook: every search lists every always-applies decision and rule as one short line (ID and the start
  of its summary). Those named in `exact_refs` and those matching the question come in full; any other is one call
  away (a search with `exact_refs`, or `expand_records` inside a prepared task). `prepare_context` still returns
  every rule in full, as before. `required_view` counts the lines and the rules in full. Measured on a sample of 62
  rules: their part of a 65,536-byte search fell from 58,468 to 9,534 bytes, and a 16,000-byte search now has room
  for 6 results instead of 1.
- A search sent without a budget gets about 1% of the chat's reported context window (at about 4 bytes a token),
  between 16,000 and 65,536 bytes: 40,000 for a 1,000,000-token chat. When the app does not report the window the
  search keeps 16,000. An explicit `budget.max_bytes` always wins. Every search reply says what it used and why
  (`data.search_budget`), and the health status shows it too.

## OpenClaw

OpenClaw (2026.11.1 or later, the version tested) is the first app beyond Claude Code, Codex and Cowork with full
support: each message from the person is captured, checkpoints are asked for automatically, and its chats save
through Project Memory's own connection with a switch of their own, "Let OpenClaw save without asking".

- Setup finds OpenClaw and, after a backup of OpenClaw's settings, links a small Project Memory plugin into it (plain
  JavaScript, no dependencies, never sends message text, fails open) and adds the memory connection. It sets only
  its own entries and leaves anything the person set; removing OpenClaw, Uninstall and going back to an earlier
  release take out only what Setup added. OpenClaw needs Node.js 24.16 or newer and gives the plugin conversation
  access.
- The plugin reads OpenClaw's events: the person's message (the first prompt of a run), the end of a turn (a
  checkpoint request comes back as one extra pass), OpenClaw's own token counts and window for the context meter,
  and compaction (reported only: OpenClaw does not let a plugin stop it, so checkpoints are asked for early).
- A chat's key is `openclaw:` plus its session, and after `/new` its revision. The connection serves only projects
  set up for OpenClaw and only `openclaw:` chats (another app's key is refused `HOST_MISMATCH`). Saving uses
  OpenClaw's own grant (`openclaw_standing_grant`), so no app's grant covers another app's chats; with the switch
  off, discover and the refusal say how to turn it on (`data.openclaw_saving`).
- OpenClaw reads only the first 20,000 characters of a workspace's AGENTS.md. Helper sessions an OpenClaw chat
  starts are not captured yet.

## The control panel

- The context gauge uses the chat's real window when the app reports it (1,000,000-token chats included) and never
  shows more than 100%. When the window is not reported, the panel shows the tokens used instead of a percentage.
  The data carries `window_tokens`, `window_known` and `window_basis` for each chat.
- The always-applies ring on each project card says what it measures: how much of the 256 KB a new chat carries the
  rules take. It opens the project's Always applies page, which shows both limits and, when the ring is orange,
  points to the largest rules first.
- A hand-over pack: a readable document of one project's memory for a teammate or a client (accepted decisions and
  rules, open questions, recent progress, which app saved what), with sections to pick and a privacy check first
  (email addresses, phone numbers, account and card numbers, passwords and keys are listed and removed unless kept).
  No IDs, hashes or folder paths. Saved as Markdown or HTML; the HTML can be printed or saved as PDF from a browser.
  It only reads memory.
- The memory map as a navigator: a Lines switch (Constellations, Trails or None); Trails draws only real connections,
  as arrows from older to newer. Picking a memory lights its story as a dated path, with Before and After (and the
  arrow keys) to walk it and Play to show it with captions. Nearby by meaning lists the closest memories from the
  search fingerprints the project already keeps (no model is run). What now? buttons: ask a chat about it, find
  everything about it, check it for clashes. A hand moves the view: Space and drag, the middle button, a trackpad;
  pinch or the wheel zooms towards the pointer; a throw glides and slows; one button fits the whole map.
- The map as a planetarium: stars that mean something (decisions and rules brightest, new memories blue-white, older
  ones warmer), a slow deep star field, a telescope lens on the picked memory, shooting stars for new saves, and
  optional ambient music made in the panel (off until switched on, one click off, a volume slider). Reduced motion is
  respected.

## Setup

- A Control panel icon on the desktop: after Install / update, a ticked box on What's left puts it there (it can be
  added or removed later). Double-clicking opens the control panel in the browser, with no Setup or Terminal window.
  On a Mac it is a small app (it can go in the Dock); on Windows a shortcut. It follows updates; Uninstall (with no
  project left) and Go back to an earlier release remove it; a missing or moved install shows a plain message.
- Setup's note about keeping Claude Code's chat logs for a year now says what it does: older chats stay on this
  computer and can still be opened.

## What ships

What is delivered carries the app, what installing needs and the user's documents. Comments and documents describe
what the software does; a release check runs on every build before it is delivered.

## For the AI

The managed instructions block adds: a new request (mode `additional`) for a separate piece of work, beside revise;
`has_more` on a long status; the search budget and the thin rulebook in "Recall and sizes"; Claude Code's own
notices are not the person's messages. AGENTS-DETAILS and the API reference have the details.
