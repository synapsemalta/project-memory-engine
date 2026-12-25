# Project Memory MCP 6.1.0

This server uses the same core as the JSON CLI. Start it with an explicit allowed project root:

```sh
python project_memory_server.py --root /absolute/project
```

Install this directory into an isolated Python environment with the declared MCP dependency when needed. The package supports SDK entry points 1.x and 2.x; validation reports identify the versions actually exercised. The default catalog has seven tools: memory_call, memory_discover, memory_task_open, memory_prepare_context, memory_commit, memory_checkpoint_task and memory_changes. `memory_call` handles other typed operations. `--legacy-tools` adds compatibility names; schema-7 writers still use core validation or refuse.

The `.mcp.json` bundled with each plugin registers the optional embedding bridge only. Register this full server explicitly in the host with the project's allowlist; do not assume host-wide root variables or invent a chat identity. Multiple `--root` arguments are allowed. An explicit --no-direct-io requests offline-copy; otherwise the stored profile applies.

Requests and receipt envelopes are documented in the skill's references/API-6.1.md. The server cannot attest human acceptance from a caller-provided approval string. Integrations must provide an independent approval adapter, or use the documented human TTY path.

Real stdio validation is separate from live GUI-host qualification. No tool response or test report here proves the host injects native compaction events correctly. Candidate status and runtime evidence appear in the outer package's validation folder.

Real stdio tests exercised SDK 1.30.0 and 2.2.0. Core responses use one compact JSON text block with the receipt-preserving serializer. The budget applies to that complete API envelope; protocol framing and escaping add measured wire bytes. Host-injected content and actual model tokens remain unobservable.
