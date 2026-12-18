# serializability-check-tables — Exhaustive schedule test with tables
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/385
---
## Context

`test_mvcc_serializability.py` (decision 005) runs the real MVCC store on every interleaving of two small
transactions (three in the nightly run) and checks each history against an oracle that replays the committed
transactions one after another. It found bugs in the validation that hand-written schedules missed. `table-reads`
changes exactly that validation: prefix reads, `read_object` and `insert_object` with their own set of read ids.
The exhaustive test does not know these operations yet.

## Decision

- The operations of the schedule space (`system/playground/schedules.py`) gain a prefix read, `read_object` and
  `insert_object`, and the objects live in two tables of one namespace (ids built with `keys.py`).
- The oracle learns to replay the new operations; it already compares every read and the final state.
- The space is chosen as representatives of the cases of the validation (write inside or outside the read prefix,
  insert of a key that was absent or present, read of an absent id), so the two-transaction run in the regular test
  job is no larger than today's; three transactions stay in the nightly run.
- The test checks itself as today: it must find the lost insert in a store that does not record `read_ids`, and a
  phantom across tables in a store that ignores the prefix.
- No Rust source changes.

## Consequences

**Positive:** the new validation rules are checked over all schedules of the space, not only over hand-written
ones.
**Negative:** `schedules.py` grows; the nightly three-transaction run takes longer.

## Out of scope & deferred

- Catalog operations (`create_table`) in the schedule space.
- Snapshot isolation with tables, beyond what the existing test covers.

## Alternatives rejected

- Folding this into `table-reads`: that MR would grow by the oracle work; the checks are an independent concern.
- Hand-written schedules only: they missed the last bugs in this area.

<!-- notes below: skill never overwrites past this marker -->

### Design review by agy (2026-12-18), to apply in `/develop`

- `insert_object` has an observable outcome: `run_schedule` catches `DuplicateKeyError` (not every `KeyError`), the
  transaction goes on, and the oracle requires that the key is present in the serial replay exactly when the
  concurrent run raised it, changing the state only for a successful insert. A transaction whose only write was a
  refused insert counts as read-only for the serialization point.
- An abort whose `TransactionAbortedException` has a cause is a store error, not a conflict: every row of the space
  is valid, so validation must never raise.
- The self-checks are: a store whose validation ignores non-empty prefixes misses an intra-table phantom (found by
  the oracle); a store whose validation ignores the prefix aborts across tables (found by a counter that requires
  committed writers that read table 1 while another transaction wrote a matching row of table 2); a store that does
  not record `read_ids` lets a lost insert through. A counter also requires schedules with a `DuplicateKeyError` and
  a commit after it.
- Instead of one larger space, several focused spaces keep the regular run near today's size: one for prefix reads
  across two tables (with and without where clause, empty prefix, a read of table 2 for write skew across tables),
  one for `read_object` and `insert_object` (present and absent ids, a write after a refused insert, an unchanged
  update, own writes read back); the nightly run adds small three-transaction spaces for these and a space with a
  voluntary abort after `insert_object`.
- Tables `s/t/` and `s/t2/`: the second name extends the first, so the trailing `/` of the prefix is tested too.
- `ExecutedDataOperation` and `Difference` get an explicit outcome per kind (rows of a read, a row or absent for
  `read_object`, inserted or duplicate for `insert_object`) instead of `None` as "no read"; `mvcc_playground.py`
  keeps working. `DataOperation` refuses fields that do not belong to its kind.
