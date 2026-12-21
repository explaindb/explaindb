# sql-in-subquery-grouped-general — IN subqueries with a computed output or several tables
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/446
---
## Context

Step `sql-in-subquery-grouped` (!439) reads an uncorrelated IN subquery with GROUP BY or HAVING as a derived
table: `x IN (SELECT y FROM t GROUP BY … HAVING …)` becomes
`x IN (SELECT * FROM (SELECT y FROM t …) AS unnamed_subquery)`.
It still refused an aggregate or an expression as the output of the subquery and a subquery over several tables; its
decision record notes that the same rewrite would serve them. The user decided on a small follow-up MR.

DuckDB 1.1.3 (checked, on `t(a, b)` = (1,1), (1,2), (2,5), (3,1) and on the shop rows of the tests):
`a IN (SELECT sum(b) FROM t GROUP BY a)` keeps 1, 1, 3 and `NOT IN` keeps 2; `a IN (SELECT a + 1 FROM t GROUP BY a)`
keeps 2, 3; `count(*)`, `max(b) … HAVING count(*) > 1`, a constant, several tables (comma, LEFT JOIN, SEMI JOIN),
grouped or not, all work. A NULL among the rows of the subquery, e.g. of `CASE WHEN a > 1 THEN a END` or of
`sum(CASE WHEN b > 3 THEN b END)`, makes `NOT IN` keep no row. `a / 0` is a DOUBLE infinity, not NULL. `*` over
several tables (not counting a SEMI JOIN) is a Binder Error ("Subquery returns 2 columns - expected 1"), as is `t.*`
of a table that the SELECT list does not see. An INTEGER `IN` a DOUBLE (`avg`) compares as DOUBLE; a DECIMAL `IN` a
DOUBLE as well.

## Decision

- **The same rewrite.** An IN subquery becomes a derived table whenever its rows are no column of one table: with
  GROUP BY or HAVING, with several tables in FROM (also LEFT, RIGHT, FULL, SEMI or ANTI JOIN), or with an output that
  is no column (an aggregate, arithmetic, CASE, a constant). From there on derived tables (7b) and semi joins (7e) do
  the rest, as for !439; the plan computes the rows of the subquery as the build side of `SemiJ` or `AntiJ`.
- **Name of the output.** An output without a name gets the name `_col_0` inside the derived table, with `_` appended
  while the statement writes that name, so no clause of the subquery reads it. IN reads only the values, so DuckDB's
  name of the output (`sum(b)`) is never shown, and it would be no valid column name here.
- **NULL.** The existing check refuses a semi or anti join key over a column of a derived table that may be NULL;
  this now also covers a CASE without ELSE (outside aggregates or in the argument of `sum`, `avg`, `min`, `max`), which
  counted as never NULL before. So `NOT IN` is only translated when the subquery returns no NULL, where the anti join
  gives DuckDB's rows. Refused: an aggregate without GROUP BY (NULL over no row), a column of the padded side of an
  outer join in the subquery, a CASE without ELSE. `count(CASE … END)` is never NULL. The check refuses such a key for
  `IN`, too, although a NULL there would only match nothing.
- **Types.** The existing checks of join keys apply: a computed number of a derived table as the key of a DECIMAL
  column is refused (it may be a DOUBLE), a number against a string or a date is a `ValueError`.
- **What DuckDB rejects.** `*` over several tables (unless EXCLUDE, REPLACE or RENAME, which are refused elsewhere) is
  a `ValueError` "Subquery returns more than 1 column - expected 1" before the lookup, which does not know the number;
  `t.*` is checked against every table the subquery's SELECT list sees. An aggregate in the SELECT list of an IN
  subquery belongs to the subquery, not to the WHERE of the query.
- **Unchanged:** ORDER BY and LIMIT in the subquery, a correlated subquery and a subquery inside an IN subquery are
  refused.

## Consequences

**Positive:** no new concept; the forms of IN that TPC-H does not need but students write (`IN (SELECT max(…) …
GROUP BY …)`, a join in the subquery) translate; a CASE without ELSE in a derived table is no longer taken for a value
that is never NULL, which also makes a join or a NOT over such a column refused instead of wrong.
**Negative:** the graph and messages show `unnamed_subquery._col_0`, names the user did not write; `IN` over a column
that may be NULL is refused although it would be correct.

## Out of scope & deferred

- A semi join for `IN` that ignores NULL keys of its build side.
- The exact DECIMAL type of `sum` over a DECIMAL column as a join key.
- ORDER BY and LIMIT in the subquery, correlated subqueries, a subquery inside an IN subquery.

## Alternatives rejected

- DuckDB's name of the output (`sum(b)`) as the column name: it is no valid column name and IN never shows it.
- A column alias of the derived table (`AS unnamed_subquery(k)`): the SELECT of the derived table still needs a valid
  name for its output.
- Refusing only `NOT IN` over a CASE without ELSE in the subquery: a column of a derived table with such a CASE would
  still count as never NULL in joins and under NOT.

<!-- notes below: skill never overwrites past this marker -->

### Notes from the design review (agy, 2026-12-20, two rounds)

- `t.*` is checked against every table that the subquery's SELECT list sees (not those of a SEMI or ANTI JOIN), so
  `t.*` of an unknown table is a `ValueError` also with several tables and ORDER BY.
- The `ValueError` for `*` over several tables leaves out `* EXCLUDE`, `REPLACE` and `RENAME`, which may leave one
  column; NATURAL JOIN and USING are refused before.
- Checked: `NULL`, `NULLIF` and comparisons as outputs are refused; aggregates in the WHERE or ON of the subquery are
  a `ValueError` from the subquery's own check, which makes the separate exception for the SELECT list of EXISTS
  redundant (removed).
