# sql-correlated-in — IN and NOT IN subqueries correlated with the table of their left side
**Date:** 2026-12
**MR:** link TBD
---
## Context

SQL-92 step S5, part 2 (split from the simple unnesting of scalar subqueries on review). `x IN (SELECT y FROM t
WHERE c)` is translated as `SEMI JOIN t ON x = y AND c` from the table of `x`, `NOT IN` as an ANTI JOIN, but a
subquery that read any column of the query was refused. The ON of a semi or anti join already takes an equality of
a column of each side as a column pair and any other condition over both sides as a residual (step
`sql-exists-unnesting`).

DuckDB 1.1.3 (checked on the shop data): `c.nation_id IN (SELECT o.id FROM orders o WHERE o.customer_id = c.id)`,
the same with NOT IN, a residual `o.total > c.nation_id`, an outer-only condition `c.nation_id > 1` inside NOT IN
(no filter of the query) and an OR over both tables all give the rows of the semi or anti join with that ON.

## Decision

- A correlated IN subquery over one table that reads only columns of its own table and of the table of `x` becomes
  the semi or anti join as before; its condition is part of the ON, so the correlation is a column pair or a residual.
  Its output is a column of its own table, so `x = y` is a column pair. The existing checks stay: `NOT IN` only
  over columns that cannot be NULL, no left side of a padded table.
- Still refused ("a correlated subquery"): a subquery that reads another table of the query (a semi edge has two
  ends), and a correlated subquery that needs a derived table (GROUP BY, HAVING, several tables, a computed output).

## Consequences

**Positive:** a two-line change makes the common correlated IN translate, without a new concept.
**Negative:** a correlated IN over several tables or with an aggregate stays refused.

## Out of scope & deferred

- Correlated IN and EXISTS subqueries over several tables or with aggregates (their body as a derived table, the
  correlation outside), correlation with another table of the query.

## Alternatives rejected

- Rewriting a correlated IN into EXISTS: `NOT IN` and `NOT EXISTS` differ once a NULL appears, and the checks of the
  IN path that keep them apart would be lost.

<!-- notes below: skill never overwrites past this marker -->

## Review notes (round 1: Fable diff review)

- An output that is a column of the query (`x NOT IN (SELECT d.y FROM t WHERE …)`) made `x = y` a residual over the
  query's table, which escapes the check of NULL keys; with a NULL there, the anti join kept a row that DuckDB's
  NOT IN drops. The output of a correlated IN subquery must now be a column of its own table, so `x = y` is always a
  column pair; the other form is refused.
- The refusal texts no longer call every translated IN subquery uncorrelated; a correlated one that needs a derived
  table says so.
- Tests: the edge's pairs and residuals, the NULL cases, a correlation with a padded table, and correlated IN next
  to an outer join, in a derived table, a WITH query, an unnested scalar subquery and under GROUP BY.
