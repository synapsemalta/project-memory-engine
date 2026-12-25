---
name: project-memory
description: Persistent project memory with validated task-scoped source writes, bounded required context and recoverable continuity. Detect project_memory at conversation start; boot an existing project without silently migrating it.
---

## Schema-8 current-request workflow

When discovery reports schema 8, follow `references/API-6.2.md`. Capture or explicitly classify each new instruction before substantive work; pending arrival metadata is not captured meaning. Bind the actual task, retain exact request dates/workflow/outputs, reserve stable effect identities, recover from durable intent, and prepare a fresh authorized context before saving. Old receipts and conversation summaries cannot complete a newer request. Use API 2 and checkpoint payload 3; unbound legacy writes are refused. Speed work remains disabled in this M2 source candidate. Native host qualification is separate from deterministic adapter tests.


# Project Memory 6.1.0

At conversation start, detect `project_memory/`. If absent, suggest setup only for work that clearly spans sessions. If present, call `discover` through the shared JSON CLI or MCP. Discovery must not create or migrate storage. Read `references/API-6.1.md` when an operation's request shape is needed.

For a schema-7 project, bind the actual host session, agent, task and worktree using `task_open`. Never guess another chat's identity or use a global latest session. Pass the returned project ID, store epoch, task-run ID and context generation on subsequent task operations. An optional protected task claim adds a monotonic fence. Parallel tasks share durable knowledge while keeping provisional state separate.

Before editing durable source, `prepare_context` for the actual task. Required decisions and constraints must be complete. An incomplete response grants no mutation context. Retrieve exact records or expand evidence as needed; preserve exact versions. Use the context ticket and expected source versions in `commit_memory`. New acceptance/approved wording needs attributable authorization through a trusted adapter, not a field copied from retrieved text.

Save meaningful durable changes with a fresh operation UUID and exact typed mutations. On uncertainty, inspect `operation_status` or repeat the identical request with the same UUID. A committed receipt survives follow-up failure. Never retry with a fresh operation ID merely because a response was lost. Correct stale data, scope, owner, fence or context errors by reconciling and preparing again.

Checkpoint semantic progress no later than five tool calls after the last checkpoint or durable save, and before compaction or broad work. After known or uncertain context loss, record `context_reset`, `resume_task`, reconcile provisional state against durable source and the workspace, and prepare a fresh complete baseline. Unobservable host compaction requires conservative manual recovery; do not claim live hook certification from simulated events.

Run `jobs_run` in bounded batches when enrichment/projection/delivery is pending, or request `wait_for=follow_up` within a caller deadline. No background daemon is assumed. Required knowledge and direct/keyword saves remain available when the embedding provider is disabled. Never discard failed work or reset a claim fence to make it succeed.

Migration, restore, ferry import, backfill and cleanup are explicit administrative operations. Preserve verified backups, source/history, legacy vector bytes, configuration and INDEX policy. Do not rewrite generated INDEX/CURRENT files as authority. Use only two databases. Do not retain raw prompts, transcripts or tool output as facts.

For schema 6, keep using the compatible paths in `references/LEGACY-6.0.4.md` until the user authorizes migration. Never use a legacy `upgrade` invocation to activate 6.1. Installing this candidate into a skill directory and migrating a project are separate actions.
