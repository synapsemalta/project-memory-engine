# Working on the engine's source

For an AI assistant (or a person) that changes this source. To use Project Memory, read START-HERE.md.

- The scripts live in `codex-skills-folder/project-memory/scripts`. The same files are copied byte for byte into both plugin
  folders, to `skills/project-memory/scripts` and `mcp-server`. Change the first one and copy it to the four others: the tests
  compare them, and the servers run the copies.
- Tests are in `release-tests`. From this folder: `MEMORY_DIRECT_IO=1 python3 -m pytest release-tests/test_continuity_core.py`.
  They make their own stores in temporary folders. Never point a test at a real project's memory.
- Every changed file breaks the seal (SHA256SUMS.txt, SOURCE-MANIFEST.json), and `VERIFY-PACKAGE.py` says so until the package
  is sealed again.
- What must stay true: a decision or a rule applies only after the person accepted it. Nothing an AI sends counts as that OK.
  A refusal says what to do next and never loses what was sent. Handoff stays disabled and `qualified_profiles` empty.
- Both stores are the person's data. No change may drop a table, a row or a sidecar file (`-wal`, `-shm`) of a real store.
