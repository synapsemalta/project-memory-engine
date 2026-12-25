# Project Memory 8.0.3 release candidate

8.0.3 (November 2026): a tidy-up pass saves through the project's memory server. API 2, durable schema 8,
continuity schema 3 and INDEX 2 are unchanged, and so is every stored format. Going back to 8.0.2 or 8.0.1 works
as before. Handoff stays disabled and qualified_profiles stays empty. Everything in RELEASE-NOTES-8.0.2.md and
earlier still applies.

## A tidy-up pass saves in Codex and Claude Code

- 8.0.1 let a tidy-up pass save what lasts: `memory_consolidation_disposition` takes `promote` and `propose`, and
  the engine makes the guarded save itself. Called through the project's memory server, the MCP server that Codex
  and Claude Code use, that save was refused every time with `CURRENT_REQUEST_CAPTURE_REQUIRED` ("stopped at the
  step prepare"), and nothing was saved. A pass could still keep and drop notes, so it ran and promoted nothing.
- The cause: every call through the server builds a fresh engine core, and the server decides what that one call
  is given. It gave a current-request observer to `prepare_context`, `request_complete` and `resume_task` only,
  and the save that a disposition call prepares for itself had none. The server now gives that call one too, for
  a chat with its own turn identity (Codex) and for a chat under the person's standing grant (Claude Code).
- Nothing else about saving changed: the same captured request, the same grant, the same checks. A project whose
  "Claude Code may save without asking" switch is off still saves nothing, and the reply still says how to turn
  it on.
- Notes that a pass on 8.0.1 or 8.0.2 could not save went back to the queue. They are still there, and the next
  pass saves them.
- The Cowork connector and OpenClaw were not affected.

## The written steps

- `"origins"`, the other notes of a pass that say the same thing, belongs to the note's item, beside `"promote"`
  or `"propose"`. Inside it the call is refused. The rules block and the step-by-step part now say so.

## The check that was missing

- The tests of 8.0.1 called the engine core directly, with an observer in place before every call. No test sent
  a pass through the server's own front door. 8.0.3 adds that test
  (`release-tests/test_v803_tidy_up_front_door.py`): every call of a pass goes through the server into a core
  that holds exactly what the server gave that one call, and the tidy-up cases of 8.0.1 run again that way.
