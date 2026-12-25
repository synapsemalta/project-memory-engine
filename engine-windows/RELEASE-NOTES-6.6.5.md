# Project Memory 6.6.5 release candidate

6.6.5 fixes what the first complete Windows test runs of 6.6.4 found (Windows
Server 2022, x64). On macOS it behaves exactly like 6.6.4. API 2, durable
schema 8, continuity schema 3 and INDEX 2 are unchanged. Handoff stays disabled and
qualified_profiles stays empty. Everything in RELEASE-NOTES-6.6.4.md and earlier
still applies.

## Windows: Project Memory's own hooks and status line are recognized

- On Windows Setup writes each hook and the Claude Code status line as
  `powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand <base64>`, an
  encoded literal argument vector, so that spaces and special characters in paths
  survive. Integration observation read only the visible text of that command, so on
  Windows it reported Project Memory's own status line as absent and the Claude Code
  integration observation as incomplete.
- Observation now decodes exactly Setup's own form (that prefix, strict base64 of
  UTF-16LE text, `$ErrorActionPreference = 'Stop'; & '<word>' ...; exit
  $LASTEXITCODE` with single-quoted words) and judges the words inside it. Anything
  else, including any other PowerShell command, stays opaque as before. The pinned
  descriptor check of a chained status line is unchanged.

## Windows: steadier status-line collector start

- The private launcher that contains the status-line collector now has 5 seconds
  instead of 1 to report ready (a cold or busy Windows machine can take longer than
  a second to start Python), and a brief Windows refusal to read its readiness file
  while it is being replaced counts as "not ready yet". Nothing runs before the
  launcher's gate token, so waiting longer never runs or repeats anything. A refusal
  now names the error class.

## Setup

- Setup recorded the Cowork connector's installed files with Windows backslashes in
  its installation record, while every check names them with `/`. On Windows that
  made a second Setup run, the Codex hook review and the Claude Code status-line
  setup refuse ("The installed Project Memory components need verification"). Setup
  6.6.5 records `/` names on every system and still reads an earlier Windows record.
- The status-line shell check judges a macOS shell path by macOS rules on any
  machine. Nothing changes on a real Mac.
- Setup carries the macOS and Windows 6.6.5 engine packages.

## Known limits

- Automatic checkpoint requests still do not fire in Claude Code (planned for 6.7).
- Codex helper chats still open an empty task shell (F6); the 24-hour idle sweep
  closes them.
- Continuity deliveries of chats that never save again stay queued. They belong to
  those chats and never block anything.
- A `no_request_change` classification reopening a completed request is by design
  since 6.2; a change is planned for 6.7.
- On Windows, Setup's install-time check (166 engine acceptance methods) took about
  28 minutes on a 2-core test PC. It runs up to 4 groups at once, so more cores make it
  faster; x64 emulation makes it slower.

## Windows build 3 (same version, Windows package only)

- Checkpoints no longer hang on Windows. The engine's short helper programs (the
  checkpoint's `git` workspace snapshot, the Git helper, the Codex version check and
  the legacy hook helper) inherited the memory server's stdin, which is the host's
  request pipe. On Windows such a child blocks at start-up until the host sends its
  next message, so `git rev-parse HEAD` in a folder that is not even a repository
  stayed alive for 52 minutes and every Codex checkpoint timed out after 6 minutes
  (live test, 18 October 2026). Helpers now get an empty stdin and no console window;
  their output is read without unbounded waits; and on a timeout the whole helper
  tree is stopped (Git for Windows' `git` is a launcher whose real git is a child).
  The macOS package is unchanged: POSIX pipes do not block this way.
- Existing projects keep the files they were activated with; a project activated by
  an earlier Windows build needs a fresh activation to get the fix.
- Still known on Windows: completing a request waits for its search indexing, which
  can miss a cold search model on a slow computer (next engine release).
