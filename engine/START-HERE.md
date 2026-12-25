# Project Memory 8.3.1 release candidate

This folder is the memory engine: the part that saves a project's memory, searches it and hands it to a chat. Most people
never open it. Project Memory Setup installs it, sets projects up and updates them.

By hand, for those who want to:

- `python3 VERIFY-PACKAGE.py` checks that every file is the one that was released.
- `UPGRADE.py --project PATH` prints a plan for one project and changes nothing. With `--apply --quiesced`, once the apps that
  use the project have stopped, it updates the project. `--resume` carries on an update that was interrupted. `--rollback
  --apply --quiesced` goes back to the program files from before and keeps every memory. Neither ever restores a database.
- Set MEMORY_DIRECT_IO=1 for every program that opens a memory on this computer.

Where to read on: RELEASE-NOTES-8.3.1.md says what changed, codex-skills-folder/project-memory/references/API-8.3.1.md
describes every call, and release-tests holds the tests. Unpacking this package changes no project.

What this package does not claim: RELEASE-SCOPE.json says that no app's identity counts as verified and that handing a task
from one app to another stays switched off.
