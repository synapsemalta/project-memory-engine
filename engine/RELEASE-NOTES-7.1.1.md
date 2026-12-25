# Project Memory 7.1.1 release candidate

7.1.1 (1 Nov 2026): Project Memory Setup can keep Claude Code's chat logs for a year, so older chats stay on
this computer. With Project Memory Setup 7.1.1. For both packages (one source). API 2,
durable schema 8, continuity schema 3 and INDEX 2 are unchanged; no engine code changed (a version bump),
and nothing changes for chats. Going back to 7.1.0 works as before. Handoff stays disabled and
qualified_profiles stays empty. Everything in RELEASE-NOTES-7.1.0.md and earlier still applies.

## Setup

- Keep Claude Code's chat logs for a year (recommended): Claude Code deletes its local chat logs
  (~/.claude/projects) once they are older than cleanupPeriodDays, 30 days by default. Shown on the
  first page when Claude Code is in the run and its period is below a year, ticked by default, with the
  logs' size on that computer (file sizes and dates only, never their contents). Setup writes
  cleanupPeriodDays 365 to ~/.claude/settings.json after the integrations, through the settings-fragment
  journal it uses for the Claude Code status line: a backup first, the original value kept, nothing else
  in the file touched, a change made meanwhile refused. Its owner is claude-code-logs, not the Claude
  Code integration.
- Left alone: a longer period the person set; a value an organization manages (managed-settings.json
  or managed-settings.d, the macOS managed preferences domain com.anthropic.claudecode, the Windows
  HKLM/HKCU policy key; a policy from the claude.ai console cannot be seen and wins in Claude Code anyway);
  a settings file that is not valid JSON; a value that is not a number of days. A refusal never fails the
  run: What's left says why.
- What's left: "Claude Code keeps chat logs for a year" with Change back (after a warning; puts back
  exactly what was there, only if nobody changed it since), or Keep for a year when it was unticked or
  failed (with Not now). Disconnecting Claude Code or uninstalling keeps the period, and says so: removing
  Project Memory never makes Claude Code delete older chats.
- Setup's README heading names its version (it still said 6.4.1).

## Tests

- tests/test_claude_logs_711.py (17): a new and an existing settings file, a shorter and a longer period,
  a broken file, a value that is not days, a change made meanwhile, change back, the integration's
  removal keeping it, organization policies (file, drop-in, Mac profile), the logs' size read without
  opening them, and the Setup window (first page, What's left).
