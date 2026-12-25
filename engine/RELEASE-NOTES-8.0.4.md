# Project Memory 8.0.4 release candidate

8.0.4 (November 2026): a request that saves the same record more than once can be completed. API 2, durable
schema 8, continuity schema 3 and INDEX 2 are unchanged, and so is every stored format. Handoff stays disabled
and qualified_profiles stays empty. Everything in RELEASE-NOTES-8.0.3.md and earlier still applies.

## A request can save the same record again

- `memory_request_complete` checks every save the request made. Until 8.0.3 it asked that each saved record was
  still at the exact version that save wrote. A request that saved a record and saved it again later, for
  example a status record that is updated as the work moves on, could therefore never be completed. Every
  attempt answered `COMPLETION_EVIDENCE_INCOMPLETE`, and a read showed the earlier save as
  `known_commit_evidence_incomplete`. Each save itself was correct and nothing was lost: the request just stayed
  open.
- With search vectors on there was a second reason. Every save replaces the record's vector, so the vector that
  the earlier save had written could not be found again.
- From 8.0.4 an earlier save counts as replaced when every later version of its record was written by a guarded
  save of this same request. The latest save then carries the proof of the output and is checked exactly as
  before: the exact bytes, the request, the action and all of its follow-up work.
- What still blocks completion, on purpose: a record that another request or another chat changed after the
  save, a later version that does not come from a guarded save of this request, and a latest save whose
  follow-up work has not finished.
- A request that was left open for this reason completes after the update. Send `memory_request_complete` again
  with a new `operation_id`. Nothing has to be saved again.
- The fault is older than 8.0: releases since 7.2.0 at least have it. The correction changes no stored data.

## What a read shows

- In `evidence_reconciliation` and `source_reservation_observations` a replaced save reads `status: verified`,
  `reason: saved_source_replaced_by_a_later_save_of_this_request` and an empty `verified_outputs`. It lists
  `replaced_records`: for each record its `kind`, its `id`, the `version` this save wrote and the
  `current_version`. Its search vector job reads `effect: replaced_by_a_later_save`.
- The latest save reads as every verified save always did.

## Going back

- Going back to 8.0.3 or an earlier release works as before. A request that 8.0.4 completed and that saved a
  record more than once reads there as `completion_revalidation_required` again, because the earlier release
  makes the earlier check. Nothing is lost, and it reads as completed once 8.0.4 is installed again.

## The check that was missing

- No test saved one record twice within one request and then completed the request. 8.0.4 adds that test
  (`release-tests/test_v804_saved_twice.py`): one, two and three saves of one record, with search vectors off
  and on, a vector job that runs before and after the later save, a finished request that is revised and saves
  again, and the cases that must still be refused.
