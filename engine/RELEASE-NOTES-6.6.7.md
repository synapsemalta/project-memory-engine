# Project Memory 6.6.7 release candidate

6.6.7 fixes what the 6.6.6 live runs on a Mac and a Windows PC found (16-19 October 2026)
and adds the search model picker and a plain health report, for both packages (one
source). API 2, durable schema 8, continuity schema 3 and INDEX 2 are unchanged. Handoff
stays disabled and qualified_profiles stays empty. Everything in RELEASE-NOTES-6.6.6.md
and earlier still applies.

## Search by meaning finds every saved note

- Notes carried over from an older store when a project was upgraded kept their keyword
  entries but never got search vectors, so search by meaning could not find them. In a
  real project 1,222 of 1,350 notes were found by keywords only (956 steps, 115 files, 89
  tasks and 62 decisions; decisions in effect are always included anyway, so what was
  missing was history recall). `request_backfill` could not fix it (one task's scope, 200
  at most).
- New `memory_v65_vector_fill.py`, run by Project Memory Setup: it gives every note a vector
  from the project's model, newest first, embedding exactly the text a save embeds. The
  model is called outside any database transaction; each batch is then published in one
  short write, as finished embedding jobs under one Setup receipt, and only for notes
  unchanged since they were read (a note saved meanwhile gets its vector from its own save).
  It can stop at any point and continues next time. It refuses a copied or moved store.
- `health_status` says how many notes search by meaning can find.

## Choosing the search model

- Setup offers Qwen3 Embedding 0.6B (default), 4B and 8B, always by exact tag, and shows what
  each finds (benchmark retrieval scores: 4B adds 6.7 points in English, 5.0 across many
  languages and 12.8 in Maltese) and what it costs on this computer (download, memory while
  loaded, how long it stays loaded, and measured search and preparation times).
- A switch is safe: every note is prepared for the new model first, while the project keeps
  searching with its current model; the project's settings change only when all its notes
  are ready (the earlier `config.yaml` is kept in `project_memory/upgrade-audits/`), and
  notes saved meanwhile are caught up straight after. Each model keeps its vectors, so
  switching back is quick.
- Each model has its own match cut-off (`vector_min_cos`). After a switch Setup writes one
  calibrated on the project's own notes so the new model lets through the same share of
  pairs of notes as the 0.6B model's 0.45 did; the line is marked as Setup's, and a cut-off
  the person set is kept.
- Search questions now get Qwen's retrieval instruction (`embeddings.query_instruction`, `auto`
  = on for the Qwen3 models; `off` turns it off). Notes are embedded unchanged, so no new vectors
  are needed. On a copy of a real project (1,356 notes, 104 questions whose right answers the
  project already links) the whole search, keywords and meaning together, put more of the right
  notes in the top five (0.6B 61% to 63%, 4B 63% to 66%), and at the same cut-off far fewer
  unrelated notes got through (0.6B: two in three before, one in five now). A lower cut-off that
  kept every right note ranked worse, so the cut-offs are unchanged.
- Measured on a 16 GB Apple Silicon Mac: the 4B model holds 4.4 GB while loaded (0.6B 2.4 GB), a
  search takes 0.11 s (0.02 s), the first one after the model was unloaded 2.8 s (0.9 s), and
  preparing 1,356 notes 11 minutes (2 minutes). The 8B figure (about 7 GB) is an estimate.
- How long the model stays loaded follows the share of this computer's memory it takes (up
  to 15%: 30 minutes; up to 25%: 15 minutes; more: 5 minutes), or `embeddings.keep_alive`.
  The default model keeps 30 minutes on a 16 GB Mac and 5 minutes on an 8 GB one.
- A model counts as installed only by its exact tag (`qwen3-embedding:4b` is not
  `qwen3-embedding:0.6b`).
- Windows on Arm computers get Ollama's own arm64 build (Setup is an x64 program, so it now
  asks Windows for the real processor).

## A health answer people can read

- `health_status` adds `report`: hooks working (last seen) or not running in this project
  with the reason and the fix; saving per app; waiting background jobs by whose they are
  (this chat, other open chats, chats that ended, the project), none of which blocks saving;
  the search model, loaded or asleep, and how many notes it can find. Cowork says that no
  hooks is normal there. Counts, states and times only: nothing from any chat or file.
- A stored "unknown" no longer stands beside a live "verified in use" for the same
  connection.

## Saving, requests and tidying up

- Codex starts a helper chat after almost every real turn, and each made an empty automatic
  task. Helper chats name no chat log (36 of 36 in two real projects); real chats always name
  one, sometimes before Codex has written it. A Codex prompt with no chat log now creates
  nothing (`continuity.automatic_binding_requires_transcript`, default true).
- A message that changes nothing no longer reopens a finished request, and a finished
  request's own continuity delivery is no longer made obsolete by a later message before it
  ran.
- A later chat may close a request another chat left, when the person asks:
  `maintenance` action `close_abandoned_request` (the owning chat idle for 24 hours or closed,
  no lease). The request record is not rewritten; a receipt and a `request_closed` change
  record it, history shows it closed, and a later save of it shows it open again.
- Housekeeping after saves closes runs a chat opened itself and left, never bound to a
  request and idle for 14 days (`continuity.manual_run_idle_days`, 0 = off), and marks
  deliveries only such runs could apply as not needed, each with a receipt; nothing is
  deleted. On a copy of a real project the waiting jobs went from 682 to 244. On a slow
  computer housekeeping gets as long as the saving call took, up to 4 seconds, so a save's
  own follow-up jobs no longer wait minutes for the next call.
- IDs shaped like an IBAN bank number, such as `TASK-PM666-STATUS-20261019`, are refused only
  when their check digits are valid (a run of 13 or more digits in an ID or a path is still
  refused, as before), and every refusal names the field and what is allowed.
- A search whose model is still loading gives the question at most half the time left and
  answers by keywords, saying so, instead of running out of time (Cowork on an 8 GB Mac).

## Names and instructions

- Codex's project connection is named `project-memory` (was `project-memory-621`); its tools
  stay approved. Claude Code keeps its earlier name so it does not ask again. Labels that
  said "development" in health and watch replies are gone.
- When older project-level Project Memory hooks make the current ones stand down, the hook
  message and health say so and name the fix: Project Memory Setup, Install / update (for
  Codex, then Allow Project Memory), which backs them up and replaces them.
- The managed instruction block says older Project Memory notes outside it are out of date,
  and never to delete, move or copy away the stores' `-wal` and `-shm` files.
- The memory figure for the default model is 2.4 GB on an Apple Silicon Mac (it said 1.5), measured.
