# sql-scalar-subquery — uncorrelated scalar subqueries from SQL
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/431
---
## Context

TPC-H Q11 compares a sum per part in `HAVING` with a fraction of the total sum, computed by a subquery:
`HAVING sum(…) > (SELECT sum(…) * 0.0001 FROM partsupp, supplier, nation WHERE …)`. Q15 compares with the maximum
of a CTE: `WHERE total_revenue = (SELECT max(total_revenue) FROM revenue)`. The translator refuses every subquery.
A scalar subquery that reads no column of the outer query (an uncorrelated one) has the same value for every row of
the outer query, so it can run once, before it.

## Decision

- **Evaluation once, before the outer query.** A scalar subquery has its own query graph and its own plan. Running a
  graph runs the subqueries first; the single value of each replaces the subquery as a constant; then the outer
  graph is planned and run as before. Both modes do the same: `run_simple_plan` runs each subquery interpreted,
  the compiled test helper compiled.
- **Query graph.** `ScalarSubquery(n)` (in `query_graph.py`, as it refers to the graph) is the value of subquery `n`,
  numbered from 1 in the order of the SQL text, written `(subquery n)`; it is never evaluated or compiled on a row.
  `QueryGraph.of_query(…, subqueries=…)` keeps the graphs of the subqueries (each with exactly one output; every
  `ScalarSubquery` of the filters, join predicates, outputs and HAVING must name one of them), `str(graph)` shows
  each after the rest as `subquery n:` and its text, indented. `bind_subqueries(values)` gives a new graph without
  subqueries in which each is a `Constant`, or `Null` for `None`.
- **NULL.** `Null` is a new value of the expression trees: `None` when evaluated, `None` in compiled code, `NULL` in
  SQL. `Constant` keeps refusing `None`, so that `= NULL` is never written by mistake. Arithmetic over `Null` is
  `None`, a comparison with it false.
- **Plan.** `with_subquery_values(graph, run)` runs each subquery with `run`: no row gives NULL, one row its value,
  more rows a `ValueError` with DuckDB's message. `run_simple_plan` calls it with itself, so nested subqueries run
  first; `simple_plan` refuses a graph that still has subqueries.
- **Translation** in two phases, so that every refusal of the text, also inside a subquery, still comes before any
  lookup in the catalog: `_prepare` runs the checks of the text and takes each scalar subquery out of the SELECT list,
  WHERE and HAVING, replacing it by a placeholder and preparing it the same way; `_translate_prepared` looks up the
  tables, translates the subqueries (each must give one column after `*` is expanded) and then the query, in which a
  placeholder becomes `ScalarSubquery(n)` with the kind (number, string, date) of the subquery's output for the type
  checks. The checks of the outer query therefore never see the columns or aggregates of a subquery. A single
  unnamed output of a subquery gets the name `value` after its names are resolved, so no name of the query reads it.
- **Correlated subqueries** are refused (`UnsupportedSQLError("a correlated subquery")`) after the lookup, as DuckDB
  binds names: the subquery's own aliases, columns and output names first; then the queries around it, innermost
  first: `x.c` belongs to the first with the alias `x` (if its table lacks `c`, it is a `ValueError`), `c` to the
  first with a table that has it (with two such tables a `ValueError`, ambiguous).
- **Refused (`UnsupportedSQLError`), DuckDB accepts them:** a subquery in GROUP BY, ORDER BY or LIMIT, inside an
  aggregate (aggregates do not skip NULL yet), with ORDER BY, LIMIT or OFFSET of its own (the check of a unary plus in
  ORDER BY reads the text), `NOT` over a predicate with a subquery (a subquery without a row is NULL; NOT of a false
  comparison would be true, DuckDB's NOT NULL keeps no row), a condition without a column
  (`(SELECT count(*) FROM nation n) = 1`), every
  other subquery (in FROM, after IN, ANY or ALL) as before as `"subquery"`, `WITH`, and a parameter (`?`, `$1`),
  which DuckDB accepts only in a prepared statement.
- **`ValueError`, as DuckDB rejects them:** a subquery of two or more columns, an unknown or ambiguous column inside
  it, a comparison of a subquery with a value of another kind (a VARCHAR subquery with an INT column), as for a
  column.
- **Tests.** Shop queries with subqueries in WHERE, HAVING, the outputs, arithmetic, IN lists and inside a subquery,
  with no row (NULL) and sorted by a NULL output, against DuckDB in both modes; more than one row is an error in both
  modes. TPC-H Q11 runs in full, interpreted and compiled, with DuckDB's rows in DuckDB's order; Q2 and Q17 are
  refused as correlated.

## Consequences

**Positive:** Q11 runs as written; subqueries that are constants of the outer query run once, and the plan of the
outer query shows their values as constants.
**Negative:** a subquery runs even if the outer query never needs its value (as in DuckDB, which also fails on a
second row then); the value is known only when the query runs, so the plan of a graph with subqueries can only be
shown after the subqueries have run.

**Known differences from DuckDB:**

- Date arithmetic with a numeric subquery (`o.order_date + (SELECT max(n.id) …)`) is refused as unsupported; DuckDB
  accepts an integer and rejects a DECIMAL there.
- An aggregate over columns of the outer query only (`(SELECT max(o.id) FROM nation n)` in WHERE) is refused as
  correlated; DuckDB binds the aggregate to the outer query and rejects it in WHERE.
- A VARCHAR subquery compared with an INT column is a `ValueError` here; DuckDB fails only when it runs, and only for
  a string that is no number.

## Out of scope & deferred

- **WITH and Q15.** Q15 uses its CTE `revenue` in the FROM of the outer query and of the subquery, so it needs
  derived tables (step 7b). A CTE used once in FROM is a derived table; inlining it into a scalar subquery alone
  would not run Q15. `WITH` stays refused.
- Correlated subqueries (Q2, Q17, Q20; step 7f); `IN (SELECT …)`, `EXISTS`, `ANY`, `ALL`.
- Subqueries in GROUP BY, ORDER BY, LIMIT and inside aggregates; ORDER BY and LIMIT inside a subquery.
- Three-valued logic beyond refusing NOT.

## Alternatives rejected

- **A plan operator that joins the single row of the subquery** (DuckDB's cross product with a one-row input plus a
  check for a second row): more machinery for a value that is a constant of the outer query.
- **Running the subquery while `simple_plan` builds the plan:** a compiled run would then run the subquery
  interpreted; with the runner as a parameter each mode runs all plans its way.
- **Keeping the subquery in sqlglot's tree and teaching every check to skip it:** many checks search the whole
  SELECT (aggregates in WHERE, columns of HAVING, names with three parts) and would see the subquery's columns and
  aggregates.
- **`Constant(None)` for NULL:** `Constant` refuses `None` on purpose, so that a comparison with a plain `None`
  (`= NULL`) is a `TypeError`.

<!-- notes below: skill never overwrites past this marker -->

## Review notes (round 1)

- **Name of an unnamed output.** The name `value` was given before the names of the subquery were resolved, so
  `(SELECT n.id + 1 FROM nation n WHERE value = 2)` read it, which DuckDB rejects. A subquery's outputs now need no
  name in the checks of the text, and an unnamed single output gets `value` after `qualify`. This also makes
  `(SELECT count(*), max(c.id) FROM customer c)` a `ValueError` (two columns), as in DuckDB, instead of a refusal of
  an unnamed output.
- **Output names before outer columns (checked, kept).** DuckDB binds `customer_id` in
  `(SELECT n.id AS customer_id FROM nation n WHERE customer_id = 1)` to the output, not to a column of the outer
  query, and rejects `customer_id + 0 AS customer_id` in the SELECT list of the subquery; both as here.
