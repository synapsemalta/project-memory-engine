# Project Memory search for other apps (read-only)

A local MCP server (stdio) that lets any AI app with MCP support search the memory of the projects
Project Memory Setup set up on this computer. Added in 7.2.

- It can never save, change or delete anything. Its only engine operations are `discover` and
  `search_memory`, admitted by an allowlist in the server and again in the worker process.
- Every call runs in its own short-lived process from a verified copy of that project's own engine,
  through the Cowork connector's transport (`cowork-server`, shared, unchanged): the same registry
  checks, helper verification, private snapshot folder (`search-runtime`), bounded replies and, on
  Windows, the same job containment. Native macOS and Windows only (Linux is refused, as for Cowork).
- Every project Setup set up is searchable, whichever apps it was set up for. A Cowork saving grant
  never comes with it. A project removed in Setup is gone on the next call.
- No background chores are started and nothing is recorded.

Tools: `memory_projects` (name and folder of each project) and `memory_search` (project folder, query,
optional intent and reply size). Started by Project Memory's private Python:
`python -I -B project_memory_search_server.py [--app NAME]`. Project Memory Setup adds it to the apps
it finds and shows the settings to copy for any other app.
