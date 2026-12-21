# sql-correlated-exists-in-derived — correlated EXISTS and IN subqueries over several tables or grouped
**Date:** 2026-12
**MR:** link TBD
---
## Context

SQL-92 step S5, part 4. A correlated `[NOT] EXISTS` was translated only over one table without grouping, a
correlated `x [NOT] IN` only over one table whose output is a column (`sql-correlated-in`). Neumann and Kemper
(BTW 2015) unnest such a dependent join by pulling the correlation above the operators that do not need it: above a
join it is a filter of the joined rows, above a grouping it may read group keys only. Since
`sql-subqueries-over-derived-tables`, an EXISTS or IN subquery may read a derived table.

## Decision

- In `unnesting.py`, a correlated EXISTS or IN subquery that the translation cannot read directly (several tables, a
  JOIN, GROUP BY or HAVING, or for IN a computed output) becomes one over a derived table `unnested_n`: it keeps FROM,
  the conjuncts that read no column of the query, GROUP BY, HAVING and DISTINCT, and gives the columns `col_i` that the
  correlated conjuncts read (and, for IN, the output). The correlated conjuncts stay in the subquery's WHERE over
  `unnested_n`; the existing translation makes them column pairs and residuals of the semi or anti edge and keeps its
  checks, also that of NULL keys for NOT IN.
- A grouped EXISTS keeps its SELECT list in the derived table, so a column that is no group key is rejected as in
  DuckDB.
- Left with a reason (the refusal shows it, in the names of the query): ORDER BY, LIMIT, OFFSET, DISTINCT ON; a
  subquery of its own; an aggregate or HAVING without GROUP BY (needs the domain `D`); a GROUP BY item that is no column
  or an output name in GROUP BY or HAVING; `*` next to GROUP BY; a column of the query outside WHERE or of a query
  further out; for EXISTS a correlation over several tables of the query or without an equality of a column of each;
  for IN a correlation with another table than that of `x`; a correlated conjunct with an aggregate or a subquery; a
  correlation on a column that is no group key (needs `D`); a body that is a cross product without its correlation.
- The first check of the text, before any lookup, lets EXISTS over several tables or with GROUP BY or HAVING pass;
  the second one, after the unnesting, refuses those that are left, also uncorrelated ones.
- Invalid SQL that the rewrite would hide is a `ValueError` as in DuckDB: a name without a table that two relations of
  a correlated subquery have (also for the scalar subqueries of `sql-correlated-subqueries`), and `t.*` of several
  columns as the output of a correlated IN.

## Consequences

**Positive:** correlated EXISTS and IN subqueries over several tables or with grouping translate, with the same edges
as before.
**Negative:** a correlation on a non-key, or an aggregate over all rows, still needs the general unnesting with `D`.

## Out of scope & deferred

- The domain `D` (general unnesting); subqueries inside IN subqueries (Q20) and EXISTS inside derived tables (Q22).

## Alternatives rejected

- `SEMI JOIN (…) AS t ON …` in the FROM of the query: NOT IN is no anti join once NULLs appear, and the IN path keeps
  them apart.

<!-- notes below: skill never overwrites past this marker -->

## Plan review notes (Fable: GO with conditions)

All conditions are met: output names in GROUP BY or HAVING and GROUP BY positions are left, a grouped EXISTS keeps its
SELECT list, ambiguous names are a ValueError, EXISTS and IN correlations over the wrong tables are left with a reason
in the user's names, `t.*` is no aliased output, and the translator lift is its own MR.

## Review notes (Fable diff review)

- A name that two tables of SEMI or ANTI JOINs in the subquery have is the query's column, as in DuckDB: those tables
  are seen only in their ON, so the check of ambiguous names skips them.
- A refusal that the translation gives after the rewrite, e.g. of a key of a LEFT JOIN inside the body that may be
  NULL, names the derived table `unnested_n` and its columns `col_i`; the reasons of the unnesting itself use the
  names of the query.
- Left as before: the SELECT list of an EXISTS without GROUP BY is not checked (DuckDB rejects e.g. `upper(o.total)`),
  as for the EXISTS over one table.
