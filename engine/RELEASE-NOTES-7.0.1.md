# Project Memory 7.0.1 release candidate

7.0.1 (30 Oct 2026) makes the control panel easier to read and adds a memory's trail. With Project
Memory Setup 7.0.1. For both packages (one source). API 2, durable schema 8, continuity schema 3 and
INDEX 2 are unchanged, and nothing changes for chats. Going back works as in 7.0.0. Handoff stays
disabled and qualified_profiles stays empty. Everything in RELEASE-NOTES-7.0.0.md and earlier still
applies.

## The control panel

- Simple and Everything. One switch over the Memory map sets the map's existing layers. Simple, where
  a new view starts, shows what is saved for good (decisions, rules, notes, sources, done tasks), what
  needs the person's OK, what went wrong, and recorded links. Everything shows every layer, as 7.0.0
  did. A view the person saved stays as they left it.
- Numbers. Each topic is numbered biggest first, the same on the globe, the overview map and the list
  beside the map. Inside a topic its memories are numbered in the order the panel lists them; one the
  current view hides keeps its number and says so.
- A chat lights up what it saved. Selecting a chat turns the globe to the memories it started and dims
  the rest; its panel lists them and the requests it worked on, as the chat recorded them (never the
  person's own words). A chat with no context watch record says so; chats known only from their
  records open from a memory's trail without crowding the Chats list.
- The trail (the History tab is now Trail): the chat a memory started in, what that chat was working
  on (only when the request's saved progress names the memory), each version and who made it (and in
  which chat), the chats it was given while Project Memory keeps that note, what it replaced and what
  replaced it, and the checkpoints that touched it. Every step opens; Back returns.
- "Not watched" now says why: Claude Cowork has no hooks; any other chat without a watch simply has
  no context watch record (7.0.0 said "no hooks" for every app).

## Engine

- memory_v70_panel_data.py only, and only reads: history entries name their chat, request records
  carry their objective and produced records, and detail() adds `handed` (per record: the chats it was
  given, newest first, at most 12 listed and all counted; `since_ms`, `contexts`, `complete`).
- Tests: release-tests/test_v700_panel_data.py checks the new reads on stores saved through the API,
  and that reading never writes.

## Project Memory Setup

- After an update to a new version, the Move page no longer shows the last run's results from the
  version before (Setup remembers which version made them).
