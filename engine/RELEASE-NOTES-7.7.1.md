# Project Memory 7.7.1 release candidate

7.7.1 (November 2026): the decisions and rules that always apply reach every chat in full again. API 2, durable
schema 8, continuity schema 3 and INDEX 2 are unchanged. Going back to 7.7.0 works as before. Handoff stays disabled
and qualified_profiles stays empty. Everything in RELEASE-NOTES-7.7.0.md and earlier still applies.

## Every search gives the rules in full again

- 7.7.0 listed the always-applies decisions and rules as one line each in every search, and a chat that asked for a
  small reply got only their IDs (7.6 did the same for small budgets). Such a chat could then work without them, for
  example writing an email in a format the project's rules had settled long before.
- Every search now gives them in full whatever budget it sends, while they fit 131,072 bytes. The budget sent is for
  the search results, which keep at least 8,192 bytes of room past the rules; `data.budget_note` says when a reply
  went past the budget sent, and `data.required_view` (`mode: full`) counts the rules.
- Past 131,072 bytes the rules come as a list, each line with the start of its summary (IDs alone only when not even
  60 characters fit), the ones matching the question or named in `exact_refs` in full. prepare_context gives every
  rule in full, as before. A guarded recovery read keeps its budget, as before.

## The rules come first in every reply

- Every reply is written in reading order: `ok`, `status` and `error` first, then `data` with `required` (the
  rules), `required_view` and `budget_note` first and the other fields sorted as before. An app that cuts a long reply
  keeps the rules. The content is unchanged, and so is every digest; only the order of keys moved. The Cowork, OpenClaw
  and search connections write their replies the same way.
- The Project Memory part of AGENTS.md now says near its top: search memory once at the start of project work, read
  `data.required` first and follow it, and print it in full when calling memory from code.

## Codex reads the whole of AGENTS.md

- Codex reads 32 KiB of a project's AGENTS.md unless told otherwise. A project's own instructions and Project
  Memory's part together can be more, and then the end of Project Memory's part (how to save) never reached Codex.
- Project Memory Setup now sets `project_doc_max_bytes = 65536` at the top of Codex's settings (`~/.codex/config.toml`)
  when it is missing or smaller, after a backup and a checked edit that changes nothing else. Removing Codex in Setup
  puts back exactly what Setup changed, only while the value is still the one Setup set.

