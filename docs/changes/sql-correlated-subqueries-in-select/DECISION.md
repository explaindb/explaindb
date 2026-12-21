# sql-correlated-subqueries-in-select — correlated scalar subqueries in the SELECT list
**Date:** 2026-12
**MR:** link TBD
---
## Context

SQL-92 step S5, part 7. Simple unnesting (Neumann and Kemper, BTW 2015) covered correlated scalar subqueries in
WHERE only; one in the SELECT list or in HAVING was refused with a reason.

## Decision

- A correlated scalar subquery in the SELECT list of a query that does not group its rows (no GROUP BY, HAVING or
  aggregate of its own) is unnested as one in WHERE, always by `LEFT JOIN … ON` of the grouped derived table, as every
  row of the query stays; a `count` is read through `COALESCE(…, 0)` (the count bug). It works in any SELECT that the
  unnesting reaches, also in a derived table, next to `*`, under DISTINCT and after a LEFT JOIN.
- Not unnested, with the reason: in the SELECT list of a grouping query, where the joined value would be no group
  key, and in HAVING. Pulling the value into the grouping (or Neumann and Kemper's general unnesting with the domain
  `D`) is left for later.
- An output without a name stays refused as before ("a computed output without a name"), as DuckDB names it after the
  subquery's text, which the rewrite replaces.

## Consequences

**Positive:** the common "one row per customer with its number of orders" form runs.
**Negative:** none known.

## Out of scope & deferred

- Correlated subqueries in HAVING and in the SELECT list of a grouping query.

<!-- notes below: skill never overwrites past this marker -->

## Review notes (Fable diff review: GO)

- The refusal of a SELECT-list subquery whose correlation reads several tables now says that it stands in the SELECT
  list, so it needs a LEFT JOIN.
- Added cases: in a side of a set operation, inside CASE and COALESCE, next to the same subquery in WHERE, and with
  output names like those of the unnesting.
- Left as is: a refusal message may name the derived table `unnested_n` of the rewrite; HAVING without GROUP BY over a
  column outside an aggregate, which DuckDB rejects, is reported as unsupported.
