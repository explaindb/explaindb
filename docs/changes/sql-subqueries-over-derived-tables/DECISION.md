# sql-subqueries-over-derived-tables — IN and EXISTS subqueries that read a derived table
**Date:** 2026-12
**MR:** link TBD
---
## Context

SQL-92 step S5, part 3 (split off on the plan review of the unnesting of correlated EXISTS and IN subqueries over
several tables). An IN or EXISTS subquery could read only tables of the catalog: a derived table written inside it,
also a query of `WITH` that is inlined there, was refused as "subquery". The semi and anti joins already read derived
tables: `x IN (SELECT … GROUP BY …)` is read from the derived table `unnamed_subquery`, and `SEMI JOIN (SELECT …) AS t
ON …` is translated.

## Decision

- A derived table that is an item of FROM of a translated IN subquery or of an EXISTS subquery is translated like any
  derived table: the semi or anti edge goes to it, its columns are pairs or residuals of the edge.
- The derived table itself must not read the query (as everywhere, "a correlated derived table (LATERAL)" or, inside
  an IN subquery, "a correlated subquery"); scalar subqueries and EXISTS inside it stay refused.
- A query of `WITH` read inside an IN or EXISTS subquery now works, as `WITH` is inlined as a derived table.

## Consequences

**Positive:** a one-condition change; uncorrelated derived tables, set operations and queries of `WITH` inside IN and
EXISTS translate, and the unnesting of correlated EXISTS and IN subqueries over several tables (next step) can write
its derived table there.
**Negative:** none known.

## Alternatives rejected

- Rewriting such a subquery into `SEMI JOIN (…) AS t ON …` in FROM: `NOT IN` is no anti join once NULLs appear, and
  the checks of the IN path that keep them apart would be lost.

<!-- notes below: skill never overwrites past this marker -->

## Review notes (Fable diff review: GO)

- The README lists the IN subquery directly inside an IN or EXISTS subquery as still refused.
- Tests pin the semi and anti edge to the derived table and the refusals of ORDER BY and LIMIT in it.
- Left as is: a derived table inside an IN subquery that reads another table of that subquery is refused with the
  message about a correlated IN subquery, not about LATERAL; both refuse it.
