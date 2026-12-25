# Project Memory 6.6.6 release candidate

6.6.6 fixes what the first live runs on a slow Windows PC (Windows 11 on ARM,
18-19 October 2026) found, for both packages: the macOS and the Windows
engine are built from one source again. API 2, durable schema 8, continuity schema 3
and INDEX 2 are unchanged. Handoff stays disabled and qualified_profiles stays empty.
Everything in RELEASE-NOTES-6.6.5.md and earlier still applies.

## Search indexing no longer blocks finishing a request

- Completing a request needs the search vectors of what it saved, and making a vector
  needs the local search model. A cold model took 4.6-5.2 s to load on the test PC, but
  embeddings ran inside whatever time a call had left (1 s of housekeeping after a save,
  a few seconds of a 5 s save). Each such attempt gave up during the load, Ollama aborts
  a load when its caller gives up, so the model never warmed, and `request_complete`
  refused with `COMPLETION_EVIDENCE_INCOMPLETE` until someone ran `jobs_run` with 30 s.
- An embedding job is now claimed only when the call has time for it. While Ollama
  reports the model unloaded, a job needs about 8 s (or 1.5 times the cold load this
  process measured, plus 1 s); a loaded model needs three times its observed call time.
  Otherwise the job stays queued, unclaimed and with its attempts unchanged, other job
  kinds go on, and a background model load starts (an empty request; no text is sent).
- `memory_request_complete` first runs this task's due follow-up jobs in a separate
  worker for up to 20 s (`continuity.completion_follow_up_seconds`, 0 = off), waiting
  briefly for a retry time, a busy embedding slot or a loading model, and after a saved
  completion it runs the completion's own INDEX and continuity jobs (up to 10 s). Its
  checks and its answer are unchanged; nothing here can complete a request without its
  evidence. In the live tests a close-out took a refused completion, a `jobs_run` and a
  second completion; now it takes one completion.

## A stuck embedding claim no longer blocks every other embedding

- An embedding claim held the single embedding slot for 120 s whatever its worker's
  budget, so a short call that could not release its claim in time made every other
  embedding wait, and `jobs_run` reported `no_due_job` (the Codex pin job's vector waited
  11.5 minutes, 0 attempts). A claim now lasts at most 30 s beyond its worker's budget.
- `jobs_run` says why embeddings wait: `stop_reason` `embedding_slot_busy` names the job
  holding the slot and when its claim ends (`data.embedding_wait`), and
  `embedding_model_loading` gives the time needed and whether a background load started.

## The search model is asked for less memory and stays loaded longer

- Every embedding request (engine, Setup's search check, the Cowork bridge) names the
  same runner options, a 4,096-token context, so Ollama never reloads the model between
  them. Without a pinned context Ollama sized it from the computer's memory: 32,768
  tokens from 24 GB, about 5.8 GB instead of 1.5 GB for qwen3-embedding:0.6b.
- Requests ask Ollama to keep the model loaded for 30 minutes after its last use (was
  5), so a work session rarely meets a cold model. Neither value is part of a stored
  vector's fingerprint, so existing vectors stay current and nothing is re-embedded.

## Fewer steps and plainer words

- `memory_request_plan_action` computes `action_sha256` when it is left out (agents with
  no Python or Node on the PATH could not compute it); a supplied digest must still match.
- Search: provisional notes match words whatever their endings ("filtering" finds
  "filters", "pinned" finds "pin"), and when nothing matches, the three newest notes come
  back, labelled `matching: "recent_unmatched"` (a broad question such as "what did we do
  last time?" found none).
- Health: `automatic_checkpointing_note` explains each state in one sentence:
  "unverified" while hooks are seen working means only that the host is not formally
  qualified, not that anything failed. A host that sends no chat identity with its calls
  (Claude Code, Cowork) gets a `note` in the native identity diagnostic saying that this
  is expected.
- Tidy-up passes treat notes about Project Memory's own bookkeeping (job, receipt and
  worker IDs, how a memory problem was repaired) as superseded once the request is done.
- The embedding guide warns that switching models leaves earlier vectors unused, that
  the similarity cut-off was not tuned for other models, and that a bare
  `qwen3-embedding` pulls the 8B model; the Cowork bridge's example names the default.

## Both packages: helper programs never inherit the server's stdin

- 6.6.5 Windows build 3's fix is now in both packages: the engine's short helper programs
  (the checkpoint's `git` snapshot, the Git helper, the Codex version check, the legacy
  hook helper) get an empty stdin and no console window, their output is read without
  unbounded waits, and on Windows a timeout stops the whole helper tree. On Windows a
  child that inherited the memory server's request pipe blocked until the host's next
  message, so every Codex checkpoint hung. POSIX pipes do not block this way; on macOS
  this only makes the helpers independent of the caller's stdin.

## Setup 6.6.6

- Cowork plugin: renamed "project-memory-cowork". As "project-memory" it shared the name
  of the older Project Memory plugins with hooks, and the Claude app enables an uploaded
  plugin in the settings Claude Code reads too, so Setup's hook dispatcher stood Claude
  Code's automatic capture and checkpoints down in every project once the plugin was
  imported. The dispatcher also recognises the earlier upload by its files (Cowork
  connector, no hooks) and no longer stands down for it; Setup asks to remove it.
- The plugin's embedding bridge runs with Setup's private Python instead of `uvx`, which
  ordinary computers do not have.
- Adding Cowork to a project already set up for Claude Code records the Cowork link
  (nothing in the project changes), so Cowork saving can be switched on for it.
- The activation, status-line and adapter helpers run under `python -I`.
- An earlier build of the same version is named plainly, with the steps to replace it.
- Setup carries the macOS and Windows 6.6.6 engine packages.

## Known limits

- A prepare_context whose deadline runs out after its context row was written reports
  "not committed" and leaves that unused row behind (W7); harmless, planned for 6.6.7.
- Codex helper chats still open an empty task shell (F6); the 24-hour idle sweep closes
  them.
- Windows on ARM still gets the x64 Ollama under emulation (W18); the plugin's Cowork
  connector is not yet proven on Windows, where the Claude app's local sessions use the
  project's Claude Code connection.
- Automatic checkpoint requests still do not fire in Claude Code, and a
  `no_request_change` classification still reopens a completed request (planned for 6.7).
