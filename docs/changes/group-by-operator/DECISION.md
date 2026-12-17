# group-by-operator — Operator for grouping and aggregation
**Date:** 2026-12
**MR:** link TBD
---
## Context

The push engine of `system/query_processing/operators.py` gets projection and sorting in the merge request
`project-sort-operators`; this one builds on it and adds grouping with aggregates, the last of the three operators
the user asked for. It reuses the rules set there for blocking operators: state reset at every open, unique
variable names in the generated code, no helper functions in it.

## Decision

- `GroupBy(child, group_attributes, aggregates)` groups in a hash table (a dict) and pushes one tuple per group:
  the grouping attributes, then one attribute per aggregate. Groups come out in the order in which they first
  appear in the input; the docstring states it and the tests check it.
- An aggregate is a frozen dataclass `Aggregate(function, attribute, name)`; `function` is a
  `Literal["count", "sum", "min", "max", "avg"]`, `attribute` is `None` only for `count(*)`. The constructors reject
  a missing attribute for any other function, and an output name that equals a grouping attribute or appears twice.
- SQL rules for `None`: `sum`, `min`, `max`, `avg` and `count(attribute)` skip it; `count(*)` counts rows; an
  aggregate over no values other than `None` is `None`, a count is 0. `None` is a group of its own.
- Without grouping attributes there is exactly one output row, also on empty input (count 0, others `None`), as in
  `SELECT count(*) FROM t`; with grouping attributes, empty input gives no row.
- `GroupBy` blocks like `Sort` and compiles like it: the generated code updates the aggregates in plain statements,
  with unique names drawn from the counter of `project-sort-operators`.
- Tests extend `OperatorTest`: interpreted and compiled results against expectations written by hand, including
  `None` values and groups, empty input with and without grouping attributes, `avg`, `Sort` over `GroupBy`, and
  opening a plan twice. Output names in the tests use letters only (see below).
- Documentation: the module docstring of `operators.py` and the tutorial page "Operators & the Push Model".

## Consequences

**Positive:** plans can aggregate; one operator covers both grouping and plain aggregation.
**Negative:** a `Filter` above `GroupBy` (a HAVING) compiles wrongly when an output name has digits or `_`,
because `Filter.compile` turns every run of letters into an attribute.

## Out of scope & deferred

- Grouping by sorting.
- `Distinct`.
- Fixing `Filter.compile` for names with digits or `_`.
- Vectorized grouping.

## Alternatives rejected

- Grouping by sorting: a hash table is simpler, and sort-based grouping can follow later.
- Aggregates as plain strings: the conventions ask for proper types.
- A separate aggregation operator without grouping: `GroupBy` without grouping attributes covers it.

<!-- notes below: skill never overwrites past this marker -->
