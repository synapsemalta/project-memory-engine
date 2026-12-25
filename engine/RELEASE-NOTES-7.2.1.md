# Project Memory 7.2.1 release candidate

7.2.1 (2 Nov 2026): each project's memory stays with its project by default. With Project Memory
Setup 7.2.1, for both packages (one source). API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged.
Going back to 7.2.0 works as before. Handoff stays disabled and qualified_profiles stays empty. Everything in
RELEASE-NOTES-7.2.0.md and earlier still applies.

## Why

A chat in one project could reach other projects' memory through some of Project Memory's own connections: the
Cowork connector admits every project set up for Cowork, 7.2.0's search for other apps every set-up project (its
first-page option ticked by default), and a project's own connection any folder inside its folder, so a project
stored inside another project's folder too. 7.2.1 makes the default path project-only. It is not a lock: on one
computer account any app that can open files can open a project's folder. It decides what Project Memory's own
connections hand out, so AIs do not mix projects by default.

## Engine

- A project's connection opens only its own memory (the per-project MCP server, `--root <project>`, as Setup
  registers every project): a folder inside it that holds another `project_memory/` (another project's memory, or
  a backup copy of one) is refused, `..` and links included; the project's other subfolders resolve as before;
  with several roots the most specific one decides; a root that is not itself a project (registered to serve the
  projects inside it) works as before.

## Setup and the connections that reach many projects

- Private projects: Setup's "Private projects..." marks a project private. Search for other apps never lists or
  opens it, and Cowork never does either: the Cowork connector cannot tell which project a chat belongs to, so a
  private project is left out of Cowork (`ROOT_PRIVATE`). Its own Claude Code and Codex chats keep their memory.
- Search for other apps reads only the projects ticked for each app ("Choose projects..." on the results page):
  none until they are ticked. The first page's option starts unticked and says so ("Let other AI apps search the
  projects you choose (read-only)"). A project not ticked for the app answers `NOT_ALLOWED_FOR_APP`, from the
  server and again from its worker. Removing an app's search connector forgets its list.
- Who can read it: a project's page in the control panel says who can read it through Project Memory's own
  connections, and who did: a read log of Cowork and other apps' search (the app, a digest of the chat's key, the
  operation and the time; never a query or content), the last 200 calls within 90 days, in Setup's data folder.

## Found by running the checks on a real Mac (the 7.2.0 suites on 2 Nov)

- No product bug. The tests that assumed Linux or a computer without Setup or Ollama now pass on a Mac too: the
  temporary folder's real path (on a Mac /var is a link, and Setup and Move refuse links), the SQLite-backup
  fallback tested with cloning made unavailable (a Mac clones the store with fclonefileat instead), the person's
  settings 'none' or 'not_set', no Ollama.app started by a test, the Cowork connector's 19 tools, and one timing edge.
- New tests: test_v721_project_access.py, test_v721_clone_path.py (the clone path; macOS only) and Setup's
  tests/test_project_access_721.py; the control panel's browser test checks the new "Who can read it".
