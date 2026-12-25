# Registering the Project Memory embed bridge

`project-memory-bridge` is a two-tool MCP server. It turns text into embedding vectors using a local Ollama-compatible endpoint, and does nothing else.

**Why you'd want it.** Some agents run their shell inside a sandboxed VM that cannot reach your host's `localhost:11434`. MCP servers, by contrast, run *on the host*. Registering this bridge is how a sandboxed agent gets tier-2 semantic search back. If your agent already talks to Ollama directly — Claude Code and Codex on your own machine normally do — **you don't need this**; tier 2 already works.

**What it can and cannot do.** Two tools: `embed_texts` and `embed_status`. No filesystem access. No database access. It never opens your project folder. It cannot read your memory, only embed strings handed to it. The only network traffic is to the configured endpoint, which defaults to localhost.

---

## Before you start

1. **Ollama running with the model.** Verify: `curl http://localhost:11434/api/tags` lists `qwen3-embedding:0.6b`. If not, see `skill/references/SETUP-EMBEDDINGS.md`.
2. **`uv` installed** (provides `uvx`):
   - macOS / Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
   - Windows: `winget install astral-sh.uv` — or `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"`
3. **Know the bridge's path.** Wherever you unpacked it — the folder containing `pyproject.toml`. Throughout this document that's `/ABS/PATH/mcp-bridge`. Use an absolute path everywhere; MCP clients do not expand `~` and do not inherit your shell's working directory.

Sanity check before registering anything:

```bash
uvx --from /ABS/PATH/mcp-bridge project-memory-bridge --selftest
```

That prints endpoint status as JSON and exits. `"reachable": true` with `"default_model_present": true` means you're ready. It's also a good way to prime uv's cache so the first real launch isn't slow.

---

## Claude Desktop / Cowork

Edit `claude_desktop_config.json` (create it if absent), then **fully quit and reopen** the app — it only reads this file at startup.

| OS | Path |
|----|------|
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| Linux | `~/.config/Claude/claude_desktop_config.json` |

**macOS**

```json
{
  "mcpServers": {
    "project-memory-bridge": {
      "command": "/Users/YOU/.local/bin/uvx",
      "args": ["--from", "/Users/YOU/tools/mcp-bridge", "project-memory-bridge"]
    }
  }
}
```

**Linux**

```json
{
  "mcpServers": {
    "project-memory-bridge": {
      "command": "/home/you/.local/bin/uvx",
      "args": ["--from", "/home/you/tools/mcp-bridge", "project-memory-bridge"]
    }
  }
}
```

**Windows**

```json
{
  "mcpServers": {
    "project-memory-bridge": {
      "command": "C:\\Users\\YOU\\.local\\bin\\uvx.exe",
      "args": ["--from", "C:\\Users\\YOU\\tools\\mcp-bridge", "project-memory-bridge"]
    }
  }
}
```

Use the **absolute path to `uvx`** (`uvx.exe` on Windows), not the bare name — the desktop app is launched by the OS, not by your shell, so it usually doesn't have your `PATH`. Find it with `which uvx` (macOS/Linux) or `where.exe uvx` (Windows).

If Windows refuses to launch it directly, wrap it in `cmd`:

```json
{
  "mcpServers": {
    "project-memory-bridge": {
      "command": "cmd",
      "args": ["/c", "uvx", "--from", "C:\\Users\\YOU\\tools\\mcp-bridge", "project-memory-bridge"]
    }
  }
}
```

JSON needs backslashes doubled (`C:\\Users\\...`). Forward slashes also work and avoid the problem: `C:/Users/YOU/tools/mcp-bridge`. If a path contains spaces, keep it as its own array element — do **not** add quotes inside the string.

---

## Claude Code

One command, all three OSes. `--` separates Claude's flags from the server's:

**macOS / Linux**

```bash
claude mcp add project-memory-bridge -- uvx --from /ABS/PATH/mcp-bridge project-memory-bridge
```

**Windows (PowerShell)**

```powershell
claude mcp add project-memory-bridge -- cmd /c uvx --from C:/Users/YOU/tools/mcp-bridge project-memory-bridge
```

The `cmd /c` wrapper is the reliable form on Windows, where `uvx` may resolve to a shim rather than a real executable.

Scope: add `--scope user` to make it available in every project, or `--scope project` to write it into the repo's `.mcp.json` for the whole team. Default is local to the current project.

Check and remove:

```bash
claude mcp list
claude mcp get project-memory-bridge
claude mcp remove project-memory-bridge
```

---

## OpenAI Codex

Edit `~/.codex/config.toml` (`%USERPROFILE%\.codex\config.toml` on Windows) and add:

**macOS / Linux**

```toml
[mcp_servers.project-memory-bridge]
command = "uvx"
args = ["--from", "/ABS/PATH/mcp-bridge", "project-memory-bridge"]
```

**Windows**

```toml
[mcp_servers.project-memory-bridge]
command = "cmd"
args = ["/c", "uvx", "--from", "C:/Users/YOU/tools/mcp-bridge", "project-memory-bridge"]
```

TOML basic strings treat `\` as an escape character, so on Windows either use forward slashes (shown above), double the backslashes, or use literal strings with single quotes: `'C:\Users\YOU\tools\mcp-bridge'`.

To point at a different endpoint or model, add an env table. The model must be the
one the project's `config.yaml` names under `embeddings.model` (the default is
`qwen3-embedding:0.6b`): vectors from another model never match the project's own, so
searches would silently miss.

```toml
[mcp_servers.project-memory-bridge.env]
MEMORY_EMBED_ENDPOINT = "http://192.168.1.20:11434"
MEMORY_EMBED_MODEL = "qwen3-embedding:0.6b"
```

The same `env` key works in `claude_desktop_config.json` (as `"env": { ... }`) and via `claude mcp add --env KEY=VALUE`.

---

## Running without uv

`uvx` is the recommended runtime because it handles the dependency install for you. If you'd rather not use it, install the SDK yourself and point at the file directly:

```bash
pip install "mcp>=1.2"
```

```json
{
  "mcpServers": {
    "project-memory-bridge": {
      "command": "/usr/bin/python3",
      "args": ["/ABS/PATH/mcp-bridge/project_memory_bridge.py"]
    }
  }
}
```

On Windows use the absolute path to `python.exe`.

---

## Verifying the registration

1. Restart the app (Claude Desktop/Cowork must be fully quit, not just closed).
2. Ask the agent: **"What MCP tools do you have?"** — `embed_texts` and `embed_status` should appear.
3. Ask: **"Call embed_status."** — expect `reachable: true` and your model in the list.

If the tools don't appear, run the same command from your terminal and watch stderr. The bridge logs its version, endpoint and model on startup.

---

## Using it: the ferry loop

Once registered, a sandboxed agent restores tier 2 like this. The full instructions live in the skill's SKILL.md ("Tier 2 in a sandbox: the ferry"); the short version:

```bash
# 1. What still needs a vector, and the exact text to embed
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite pending_vectors
```

2. Call `embed_texts` with those texts (this runs on the host, so it can reach Ollama).

3. Write `project_memory/.embed_ferry.json`:

```json
{
  "model": "qwen3-embedding:0.6b",
  "dim": 1024,
  "items": [{ "kind": "steps", "ref_id": "STEP-0042", "vector": [0.01, -0.02, "..."] }]
}
```

```bash
# 4. Store them (the ferry file is deleted afterwards)
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite store_vectors \
  --from-json project_memory/.embed_ferry.json
```

Searching works the same way — embed the query, write `{"model": ..., "query": [...]}`, then:

```bash
python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite search "your query" \
  --tier auto --query-vector project_memory/.embed_ferry.json
```

The header will read `[search] tier 2 (fts+vector[ferried] + RRF k=60)`.

---

## Troubleshooting

**Tools don't appear.** Nine times out of ten the client can't find `uvx`. Use its absolute path. Second most common: the app wasn't fully restarted.

**`embed_status` says `reachable: false`.** Ollama isn't running, or it's on a different port. Check `curl http://localhost:11434/api/tags` on the host. Remember the bridge runs on the host — if that curl works in your terminal, the bridge can reach it too.

**`reachable: true` but `default_model_present: false`.** The service is up but the model isn't pulled: `ollama pull qwen3-embedding:0.6b`.

**`embed_texts` errors with HTTP 404.** The model name is wrong. `embed_status` lists what's actually installed.

**Dimension mismatch when storing.** The ferry file's vectors came from a different model than the one already in the database. Vectors are keyed by model name — either pass the matching `model`, or run a full re-embed for the new model.

**Spaces in the path.** Keep the path as a single array element in JSON/TOML. Don't wrap it in extra quotes; the array already delimits it.

**It's slow the first time.** `uvx` resolves and caches dependencies on first run. Run the `--selftest` command once from your terminal to warm the cache.
