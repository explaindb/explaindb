# limit-operator — An operator that passes on only the first n rows
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/413
---
## Context

TPC-H Q3 ends with `LIMIT 10` and Q10 with `LIMIT 20`. The operators of query processing can sort, but none of them
cuts a result to its first rows. The SQL translator will need such an operator for `ORDER BY … LIMIT` (MR
`sql-order-by-limit`); this MR adds only the operator, usable alone in hand-built plans.

## Decision

- **`Limit(child, count)`** beside `Sort` in `system/query_processing/operators.py`: it pushes the first `count`
  tuples it receives to its parent and drops every later one. Above a `Sort` these are the first rows in the sorted
  order, as the limit never reorders.
- **Push based, the child is not stopped.** In the push model the child drives the loop and the limit only reacts to
  each tuple; there is no way to tell the child to stop. The child therefore still produces all of its tuples, and
  the limit counts and drops the rest. In generated code a `break` is no option either: the loop that pushes the
  tuple may be nested, e.g. the probe loop of a join, and a `break` would leave only the innermost loop.
- **Exact count.** `count` must be exactly an `int` (`type(count) is int`): a `bool`, a float or a subclass of `int`
  is a `TypeError`, a negative count a `ValueError`. `count = 0` is allowed and gives no rows.
- **State.** The interpreter resets its counter on every `interpret_open`, so a plan can be opened again. Generated
  code has a counter variable of its own (`limit_1`, `limit_2`, …) from the module's variable numbering, so two limits
  in one plan do not share it, and it starts at 0 each time the code runs. The code reads the counter in plain
  statements at the top level, no lambda or generator expression, as the generated code runs with separate
  globals and locals.
- **`dump`** prints ``Limit to `10` rows``.

## Consequences

**Positive:** plans can return the top rows of a sort, in both modes; the SQL translator can use it next.
**Negative:** a limit saves no work below it: the child still reads and computes every tuple.

## Out of scope & deferred

- `OFFSET`, `LIMIT … PERCENT`, `WITH TIES`.
- A top-n operator that keeps only the best n tuples while sorting, and stopping the producer early (a pull model or
  a stop signal in the push model).
- SQL translation of `ORDER BY` and `LIMIT` (MR `sql-order-by-limit`); vectorized and numpy variants.

## Alternatives rejected

- Stopping the child early: needs a stop signal through every operator of the push model; not needed for TPC-H.
- `count` accepted as any integral number (`bool`, numpy ints): `True` as a limit of 1 hides mistakes.
- Limit inside `Sort` (a sort with an optional count): mixes two concerns; a limit is useful without a sort.

<!-- notes below: skill never overwrites past this marker -->
