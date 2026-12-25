# Project Memory 7.0.2 release candidate

7.0.2 (31 Oct 2026) is a stability release: the engine's whole test suite was brought to no known
failures, and the five engine and package fixes that work found are in. With Project Memory Setup
7.0.2. For both packages (one source). API 2, durable schema 8, continuity schema 3 and INDEX 2 are
unchanged, and nothing changes for chats. Going back to 7.0.1 works as before. Handoff stays disabled
and qualified_profiles stays empty. Everything in RELEASE-NOTES-7.0.1.md and earlier still applies.

## The test suite

Tests that had failed for weeks for reasons unrelated to the engine they check now run, each repair
recorded (tools/fix_tests_702.py in the build notes):

- Set-up: the 6.0 acceptance suites built test projects from memory_db.py alone; since 6.5 an install
  carries the whole engine folder. Two suites need a genuine earlier engine as the historical writer.
- Older calls: the MCP server's tools are coroutines and import mcp.types; the storage guard takes
  shared=; hooks need their folder (cwd) and the chat's explicit binding (task_bind) since 6.2.1.
- Lost save acknowledgements: offline-copy saves publish through the owned working stage, not the old
  copy routine, so the probes that lose a save's acknowledgement now act where the stage replaces the
  store. The engine reports every such save as unknown and recovers it with the same operation, never
  as a false success or a false rollback. Two checks that a read publishes nothing check it there too.
- Deliberate later rules, now checked as they are: a turn id is not a message identity (6.7.0), the
  smart budget answers a status or resume past its ask in full and says so (6.7.4), a refused guarded
  read is the bounded diagnostic (6.5), completing after a checkpoint needs a consolidation decision
  (6.5), and a foreign chat's task hint keeps only its message's arrival.
- The 6.2.0 release verifier pins 6.2.0; the release tree is now held to the same structural contract
  for any release (release-tests/release_contract_702.py) plus VERIFY-PACKAGE.py, and
  test_v702_engine_fixes.py shows each check failing on a broken copy of the tree.
- A real permission outage cannot be made as root (root ignores file permissions); that test now says
  so as root and runs as a normal user.
- Skipped, each saying why: the suites that need the exact 6.2.0 checkpoint-04 engine sources
  (PM620_ORIGINAL04_SCRIPTS), and checks of the 6.1.0 release-evidence tooling retired in 6.2.0.

## Engine and package fixes

- E1 compatibility tools: memory_boot asked for an upgrade memory_upgrade never performs (read-time
  continuity settings counted as missing configuration).
- E2 status reported hook events no shipped manifest registers (Codex Interrupt; Claude Code model
  switches). It now reports each manifest's events.
- E3 the Codex and Claude Code plugins ran a hook script left at 6.5.8 (hooks/continuity_hook.py); it is
  the engine's hook again. Setup's own hooks run each project's installed copy, which was always current.
- E4 shell scripts (checkpoint.sh, setup_embeddings.sh, DOUBLE-CLICK-ME-TO-SETUP.command) were not
  executable on disk or in any release zip; they are, in the tree and in every archive and payload.
- E5 the MCP server's package metadata said 6.2.1 and named 33 of its files; it names the release and
  every runtime file.
