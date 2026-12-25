# Project Memory 6.6.1 release candidate

6.6.1 fixes what the first live tests of 6.6.0 on a Mac found (16 October 2026:
a long Codex job, a recall chat, and a first Claude Code run with a compaction).
API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Handoff
stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-6.6.0.md still applies.

## Engine

- **Clearer reference errors.** A checkpoint with text in `source_refs` was refused
  with a bare "Invalid reference fields.", and the agent read engine code to find
  out why. Reference errors now name the field and position (for example
  `source_refs[0]`) and give the expected shape `{kind, id, version}` in the
  message and in `error.details` (`field`, `expected_item`). The rules say what
  `source_refs` holds.
- **Finished requests read as finished.** `past_requests` in search showed a
  completed request as `completion_pending`, so a recall chat went digging through
  raw chat logs. When a request's completion is recorded and that completion's
  follow-up jobs succeeded, its history entry now says `lifecycle: completed` (with
  `completion_receipt_id`); while they are still running it says `completing`.
- **The capture notice names the chat.** The hook's capture notice now includes the
  chat's exact `host_session_key` and `agent_id`. A Claude Code agent previously had
  to derive `claude-code:<session id>` from adapter source.
- **Honest warning when a chat's hooks cannot be confirmed.** When memory calls carry
  no chat identity (Claude Code), the server cannot tie them to the hooks that may
  well be running. The warning now says exactly that, instead of "automatic
  checkpointing unavailable: hooks_not_observed_unconfirmed". The reason code is
  unchanged.
- **Helper-chat diagnostic.** Prompt-hook observations now keep three booleans about
  the chat log the host named (given, absolute, exists), never the path. This is to
  pin down why some Codex helper chats with no chat log still got automatic task
  shells; the 24-hour idle sweep keeps closing those meanwhile.
- **Labels and wording.** Responses say "Project Memory 6.6 engine". The tidy-up rule
  now says a pass promotes at most 10 items in up to 3 batches, and that keeping or
  dropping notes is not limited.

## Setup

- **Claude Code gets the rules.** Claude Code reads CLAUDE.md, not AGENTS.md. The
  managed CLAUDE.md block now imports AGENTS.md (`@AGENTS.md`), so Claude Code starts
  with the same rules as Codex. An unchanged 6.3 pointer block is replaced in place;
  an edited one is kept and the new block is added after it.
- **Current private Python for Claude Code.** When `.mcp.json` still starts the memory
  server with an older Project Memory release's private Python (6.4.0 on the QA
  project), Setup now points it at the current release's. Other servers and settings
  are kept, and any other interpreter is left exactly as it was.
- **Acceptance runner.** Setup's 166 retained acceptance tests run with automatic
  housekeeping off, as the engine's own runners do (they predate it and expect
  follow-up jobs to stay queued). This is what failed the first 6.6.0 install.

## Known limits (unchanged from 6.6.0)

- Claude Code can capture requests and save checkpoints, but cannot complete saves:
  its memory calls carry no proof of the current turn, so `prepare_context` refuses
  with `CURRENT_REQUEST_CAPTURE_REQUIRED`. A per-project Claude Code saving switch is
  planned.
- In Claude Code, automatic checkpoint requests and a properly sized recovery
  allowance need its status line (context readings), which Setup asks you to review.
  Without it, recovery uses a small fixed allowance and may need `recovery_end`.
- Not certified, not natively qualified; release signing is a separate step.
