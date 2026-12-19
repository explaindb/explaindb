# map-operator — A Map operator that computes new columns
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/411
---
## Context

TPC-H aggregates computed values: `sum(l_extendedprice * (1 - l_discount))` (Q3, Q5, Q10), the same times
`(1 + l_tax)` (Q1), and `sum(l_extendedprice * l_discount)` (Q6). An `Aggregate` of `GroupBy` names one attribute,
so the value must be a column of the tuple before the grouping. The arithmetic expressions (`Add`, `Sub`, `Mul`,
`Div`, `Neg`, with DuckDB's types) can be used in a `Filter`, but no operator puts their result into a tuple:
`Project` only keeps attributes, `GroupBy` only aggregates attributes and `Filter` only tests a predicate.

## Decision

- A new operator `Map(child, computations)` beside `Project`. `computations` is a `dict` from the name of a new
  column to a `Value` (a column, a constant or an arithmetic expression), e.g.
  `Map(scan, {"revenue": Mul(Column("l_extendedprice"), Sub(1, Column("l_discount")))})`. A dict keeps the order
  of its entries and cannot name a column twice. It is copied, so a later change of the caller's dict does not
  change the plan.
- Construction checks: `computations` is a `dict` with at least one entry; every name is a non-empty exact `str`
  (qualified names such as `n.revenue` pass, as the query graph uses them); every expression is a `Value`. Else
  `TypeError` or `ValueError`.
- Per tuple, every expression is evaluated on the input tuple, as the items of one SQL SELECT list: an entry cannot
  use a sibling, and doing so fails like a missing column. Dependent columns use a second `Map` above the first.
- The output is a new dict with the input columns followed by the new ones. The input tuple is never changed:
  `Relation` pushes the dicts of the caller's data, and `Filter` and `SemiJ` pass them on, so a change would alter
  the caller's data and break a second run of the plan.
- A new name that is already a column of the input tuple is a `ValueError`, checked per tuple before any
  expression is evaluated, in both execution modes (the operator knows no schema). An empty input never raises.
- Generated code rebinds `tup` to the new dict; names are written through `repr`, and the code reads `tup` only at
  the top level, never in a generator expression or a lambda. The imports of a plan include those of its `Map`s'
  expressions.

## Consequences

**Positive:** computed values can be grouped, sorted and projected; the Q1/Q6 shapes run as plans; one operator
serves every later use (SQL translation in 7a-3).

**Negative:** the name clash is found only when a tuple arrives, not when the plan is built; one more operator for
students to learn.

## Out of scope & deferred

- Vectorized and NumPy `Map` (the vectorized engine has no arithmetic yet).
- SQL translation of arithmetic over columns, GROUP BY and aggregates (7a-3), which places `Map`s; GroupBy's
  28-digit sum and Decimal `avg` (7a-3).
- A check of name clashes when the plan is built (needs output schemas of operators).
- NULL propagation.

## Alternatives rejected

- Aggregates over expressions inside `GroupBy`: mixes two concerns; a `Map` also serves `Sort` and `Project`.
- Writing the new columns into the input tuple: changes the caller's data passed on by `Relation`.
- A list of (name, expression) pairs: needs a duplicate check that a dict gives for free.
- Expressions in `Project`: changes an operator many tests and tutorials use; `Project` stays "keep columns".

<!-- notes below: skill never overwrites past this marker -->
