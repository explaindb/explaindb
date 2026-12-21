# sql-exists-in-derived-tables — EXISTS and NOT EXISTS in the WHERE of a derived table
**Date:** 2026-12
**MR:** link TBD
---
## Context

SQL-92 step S5, part 6a, the first half of TPC-H Q22, whose derived table `custsale` holds a `NOT EXISTS`. EXISTS was
translated only as a conjunct of the WHERE of the outermost query, although `_translate_select` detaches the EXISTS
conjuncts of any SELECT it translates.

## Decision

- An `[NOT] EXISTS` that is a conjunct of the WHERE of a derived table (also of a side of its set operation, a query of
  `WITH`, a derived table inside an IN, EXISTS or scalar subquery) is translated as in the outermost query: a semi or
  anti edge of the derived table's graph. `_refuse_unsupported_exists` and `_prepare` take the EXISTS conjuncts of the
  statement and of every derived table.
- Its correlation must read one table of that derived table; one that reads the outer query makes the derived table
  LATERAL and stays refused as such.
- EXISTS in the WHERE of a scalar subquery or of an IN subquery, and under OR, stays refused ("EXISTS outside a
  conjunct of WHERE").
- The case table of EXISTS now runs with and without the semi-join reduction.

## Consequences

**Positive:** derived tables with EXISTS, e.g. "the customers without orders" as a derived table, run.
**Negative:** none known.

## Out of scope & deferred

- Scalar subqueries inside derived tables (the other half of Q22), see the next MR.

<!-- notes below: skill never overwrites past this marker -->

## Review notes (Fable diff review: GO)

- An EXISTS over several tables in a derived table that reads the outer query is refused with the EXISTS refusal
  ("several tables or a JOIN … it is not unnested: the names of the statement could not be resolved"), not as LATERAL,
  as sqlglot cannot resolve the names of such a statement for the unnesting; one over one table says LATERAL.
- Before this MR, too: a derived table inside an EXISTS subquery that reads the query is refused as LATERAL, although
  it is an ordinary correlated subquery.
