# vectorized-join — Vectorized hash join
**Date:** 2026-12
**MR:** link TBD
---
## Context

The vectorized operators (`vectorized-operators`) scan, filter and collect batches but cannot join. Most plans of
the course join two relations, so without a join the vectorized mode cannot run them. The tuple mode has the
hash join `SHJ`, which builds a hash table from its left input and probes it with each tuple of its right input;
the vectorized join must give the same rows in the same order, so that the equivalence tests can compare them.

## Decision

- **`VectorizedSHJ(left, right, left_attr, right_attr, batch_size=1024)`.** It builds a dictionary from the
  selected rows of the left (build) side. For each batch of the right (probe) side it collects the joined rows and
  pushes them at once, in chunks of at most `batch_size` rows. All output is therefore pushed by the end of
  `interpret_open`.
- **Shared column names.** As in `tup | tup2` of `SHJ`, a column present on both sides keeps its position from the
  probe side and takes its value from the build side.
- **Order.** Rows come in probe order, and within one key in build order, as in `SHJ`.
- **`NULL`.** `NULL` joins `NULL`, as in `SHJ`. This differs from SQL; it is documented as a known difference and
  is fixed together with the tuple modes.
- **Tests.** In the equivalence tests: a join over a join, a filter under the build side, a filter over the join,
  one probe batch that produces more than `batch_size` rows, a key whose matches span two probe batches. A shared
  column name is also checked against expectations written by hand.

## Consequences

**Positive:** The vectorized mode runs the join plans of the course and gives the same result as the tuple modes.
Output batches stay bounded by `batch_size` even when one probe batch matches many rows.
**Negative:** The build side lives fully in main memory, as in `SHJ`. The rule for shared column names (position
from one side, value from the other) is surprising and must be explained. `NULL` joins `NULL`, unlike SQL.

## Out of scope & deferred

- `NULL` semantics of the joins in all modes: to be fixed with `/fix-bug` in the tuple modes first.
- A join on dictionary codes with a dictionary shared by both sides, for the numpy step.
- A vectorized `SemiJ`.
- Notebook, timing and tutorial page on vectorized execution.

## Alternatives rejected

- Pushing one output batch per probe batch, however large: one probe batch can produce many times `batch_size`
  rows.
- Changing the order or the rule for shared columns to something cleaner: the vectorized mode must agree with
  `SHJ`, or the equivalence tests cannot compare them.

<!-- notes below: skill never overwrites past this marker -->
