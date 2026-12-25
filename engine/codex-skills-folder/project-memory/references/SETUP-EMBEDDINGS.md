# Setting Up Local Semantic Search (tier 2)

Project Memory works perfectly well without this. Tier 1 — FTS5 full-text plus the tags the agent writes at save time — is the default everywhere and needs nothing installed.

Tier 2 adds **local embedding vectors**: a small neural model turns each memory row into a meaning-vector, so a search for "how do we keep people logged in" can find a step about "JWT refresh rotation" even with no shared words. Vector hits are merged with the full-text hits using Reciprocal Rank Fusion, so tier 2 is strictly additive — it never makes results worse.

**What it costs:** one background service (Ollama) and one ~600 MB model file on your machine.
**What it does not cost:** nothing leaves your computer. No cloud API, no account, no telemetry. The only network traffic is `localhost`.

---

## The model

**Qwen3-Embedding**, Apache-2.0, in three sizes. Project Memory Setup offers them in its
search model picker (Choose page: Search model, Change…), which shows what each one finds
and costs on your computer and can measure them there:

| Model | Download | Memory while loaded | Notes |
|-------|----------|---------------------|-------|
| `qwen3-embedding:0.6b` | 0.64 GB | 2.4 GB (measured) | Default. Quick on every computer. |
| `qwen3-embedding:4b` | 2.5 GB | 4.4 GB (measured) | Finds more (benchmark retrieval +6.7 English, +5.0 many languages, +12.8 Maltese). Offered from 12 GB of memory; suggested on Apple Pro, Max and Ultra chips with 32 GB or more. |
| `qwen3-embedding:8b` | 4.7 GB | about 7 GB (estimate) | Finds the most. Offered on Apple Max and Ultra chips with 32 GB or more and on any computer with 48 GB or more; never chosen for you. |

Measured on a 16 GB Apple Silicon Mac against a copy of a real project (1,356 notes, 104
questions whose right answers the project already links, 19 October 2026):

| | 0.6B | 4B |
|---|---|---|
| A search | 0.02 s | 0.11 s |
| The first search after the model was unloaded | 0.9 s | 2.8 s |
| Preparing all 1,356 notes (once) | 2 minutes | 11 minutes |
| How long it stays loaded on that Mac | 30 minutes | 5 minutes |
| Right notes in the top five, whole search (keywords and meaning) | 63% | 66% |
| The same with plain questions (no instruction) | 61% | 63% |

Keywords alone put 61% of the right notes in the top five on those questions, which share many
words with their answers; questions in your own words lean more on meaning.

**Change the model in Setup, not by editing `config.yaml` (6.6.7).** A vector carries its
model's fingerprint, so after a hand edit every note saved earlier is found by keywords only
until it gets a vector from the new model. Setup prepares every note for the new model
first (search keeps working with the current model meanwhile), switches the project only
when all are ready, keeps the earlier settings file in `project_memory/upgrade-audits/`,
and sets a cut-off for the new model (`vector_min_cos`, calibrated against the 0.6B model's
0.45 on your own notes; a value you set yourself is kept). Switching back is quick: each
model keeps the vectors it made. Always pin the tag: a bare `qwen3-embedding` pulls the 8B
model (4.7 GB). Other Ollama embedding models (for example `nomic-embed-text`) still work
when named in `config.yaml`, with the default cut-off, but are not tested or offered.

Install / update also prepares notes that never had a vector (6.6.7, F47): records carried
over from an older Project Memory store kept their keyword entries but got no vectors, so
search by meaning could not find them. `health_status` says how many notes it can find.

Links:

- Ollama download — https://ollama.com/download
- Qwen3-Embedding on Ollama — https://ollama.com/library/qwen3-embedding
- nomic-embed-text on Ollama — https://ollama.com/library/nomic-embed-text
- Qwen3-Embedding-0.6B model card — https://huggingface.co/Qwen/Qwen3-Embedding-0.6B

---

## Automatic setup (all OSes)

The skill ships a guided installer that does everything below and then verifies it. It prints exactly what it will install and waits for your confirmation — it never installs anything silently.

macOS / Linux:

```bash
bash scripts/setup_embeddings.sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_embeddings.ps1
```

Useful flags (both scripts): `--yes` to skip the confirmation prompt (for unattended runs), `--model <name>` to install a different model, `--db <path>` to point the verification step at a specific `memory.sqlite`.

If anything fails, the script prints the matching manual section below and exits non-zero. Re-running it is always safe.

---

## Manual setup — macOS

1. Install Ollama:
   ```bash
   brew install ollama
   brew services start ollama
   ```
   No Homebrew? Download the `.dmg` from https://ollama.com/download and open it — the app starts the service for you.

2. Pull the model (~600 MB, one time):
   ```bash
   ollama pull qwen3-embedding:0.6b
   ```

3. Verify — see "Verification" below.

---

## Manual setup — Linux

1. Install Ollama (installs the binary and a systemd service):
   ```bash
   curl -fsSL https://ollama.com/install.sh | sh
   ```

2. Make sure the service is running:
   ```bash
   systemctl status ollama || ollama serve &
   ```

3. Pull the model (~600 MB, one time):
   ```bash
   ollama pull qwen3-embedding:0.6b
   ```

4. Verify — see "Verification" below.

---

## Manual setup — Windows

1. Install Ollama (the service starts automatically):
   ```powershell
   winget install Ollama.Ollama
   ```
   No winget? Download the installer `.exe` from https://ollama.com/download and run it.

2. Pull the model (~600 MB, one time):
   ```powershell
   ollama pull qwen3-embedding:0.6b
   ```

3. Verify — see "Verification" below.

---

## Verification (identical on every OS)

1. Confirm the service is up and the model is present:
   ```bash
   curl http://localhost:11434/api/tags
   ```
   You should see `qwen3-embedding:0.6b` in the JSON list.

2. Confirm Project Memory can see it:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite probe_embeddings
   ```
   Expected last line: **`tier 2 available`**. (On Windows use `python` instead of `python3`.)

3. Backfill vectors for everything already in memory (idempotent, safe to interrupt and re-run):
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite reindex_embeddings
   ```

4. Confirm search is now using both tiers:
   ```bash
   python3 project_memory/scripts/memory_db.py project_memory/memory.sqlite search "anything"
   ```
   The header line should read `[search] tier 2 (fts+vector + RRF k=60)`.

---

## Configuration

In `project_memory/config.yaml`:

```yaml
embeddings:
  mode: auto                          # auto | off | required
  model: "qwen3-embedding:0.6b"
  endpoint: "http://localhost:11434"
  vector_min_cos: 0.45
```

- **`mode: auto`** (default) — use vectors when the endpoint answers, otherwise drop to tier 1 silently.
- **`mode: off`** — never contact the endpoint. Tier 1 only.
- **`mode: required`** — fail loudly instead of degrading silently. For people who would rather see an error than quietly lose semantic search.
- **`endpoint`** — point this at another machine to share one Ollama instance across a LAN (e.g. a Linux box using the Mac's). The environment variable `MEMORY_EMBED_ENDPOINT` overrides this value.
- **`vector_min_cos`** — minimum cosine similarity for a vector hit to count. Raise it for stricter matches, lower it for more recall. Without it, each offered model uses its own default (0.45 for 0.6B). A line Setup wrote ends with `# set by Project Memory Setup`; Setup replaces only such lines.
- **`keep_alive`** (6.6.7, optional) — how long the model stays loaded after its last use, e.g. `15m`. Without it, Project Memory picks by the model's share of this computer's memory: up to 15% of it 30 minutes, up to 25% 15 minutes, more 5 minutes (the next search after that waits a few seconds while the model loads).
- **`query_instruction`** (6.6.7, optional) — `auto` (default), `on` or `off`: whether search questions get the Qwen3 retrieval instruction. `auto` is on for the Qwen3 models Setup offers and off for any other model. Measured on a real project, the instruction ranked the right notes higher and, at the same cut-off, let far fewer unrelated notes through (0.6B: two in three without it, one in five with it); a lower cut-off that kept every right note ranked worse. Notes are embedded without it either way, so changing it needs no new vectors.

---

## Notes and troubleshooting

- **The probe is cached for 15 minutes** in `memory.sqlite.probe.json` (and mirrored into the DB's `meta` table), so a missing endpoint costs you one short reachability timeout every quarter hour, not one per command. Once the service answers, the first embedding gets a separate 30-second budget so a cold local model is not mistaken for a missing one.
- **Vectors are per-model.** Switching `model` keeps the old vectors and leaves the new model empty. Use Project Memory Setup's search model picker, which fills the new model's vectors before it switches; `reindex_embeddings` fills only the older store's own table. Nothing is deleted.
- **Roughly 4 MB of vectors per 1,000 rows**, stored inside `memory.sqlite`.
- **Sandboxed environments** (e.g. an agent whose shell runs in a VM) usually cannot reach the host's `localhost:11434`. That's expected: they run at tier 1. Restoring tier 2 there is what the v4.5 MCP bridge is for.
- **`probe_embeddings` says reachable but model_present false** → the service is up but you haven't pulled the model. Run the `ollama pull` step.
- **Nothing works and you want out** → set `embeddings.mode: off` in `config.yaml`. Search keeps working at tier 1; no data is lost.
