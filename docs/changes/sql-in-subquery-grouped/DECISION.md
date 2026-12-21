# sql-in-subquery-grouped — IN subqueries with GROUP BY and HAVING
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/439
---
## Context

TPC-H Q18 filters with `o_orderkey IN (SELECT l_orderkey FROM lineitem GROUP BY l_orderkey HAVING sum(l_quantity) >
300)`. Step 7e translates `x [NOT] IN (SELECT y FROM t WHERE c)` into a semi or anti edge from the table of `x` to `t`
and refused a subquery with GROUP BY or HAVING; step 7b brought derived tables, and a SEMI or ANTI JOIN can already
read one. The decision record of 7e names three gaps for Q18: the grouped rows need a derived relation, the subquery's
`lineitem` has the alias of the query's `lineitem`, and the output `sum(l_quantity)` has no name.

DuckDB 1.1.3 (checked, on `t(a, b)` = (1,1), (1,2), (2,5), (3,1)): `a IN (SELECT a FROM t GROUP BY a HAVING sum(b) >
2)` keeps 1, 1, 2, `NOT IN` keeps 3, `NOT IN` over no group keeps every row; `GROUP BY 1`, an output name in GROUP BY,
WHERE before the grouping, `GROUP BY a, b` and HAVING over a group key work. An output that is no group key, also with
HAVING alone or with `*`, is a Binder Error ("must appear in the GROUP BY clause"). A grouped subquery that reads a
column of the query runs; with an aggregate over such a column in HAVING it is a Binder Error ("WHERE clause cannot
contain aggregates"). A NULL group makes `x NOT IN (…)` keep no row.

## Decision

- **A derived table.** Before the lookup, `x IN (SELECT y FROM t … GROUP BY … HAVING …)` of the query, of a
  derived table or of a scalar subquery becomes
  `x IN (SELECT * FROM (SELECT y FROM t … GROUP BY … HAVING …) AS unnamed_subquery)`, with DuckDB's name for a
  derived table without a name, followed by `_1`, `_2`, … if the statement has the name already. From there on, 7b
  and 7e do the rest: the derived table is a `DerivedTableNode`, the semi or anti edge goes from the table of `x` to
  it, and the plan is `SemiJ` or `AntiJ` with the grouped rows as its build side. The derived table has its own
  scope, so the subquery's `lineitem` of Q18 is the relation `lineitem_1`.
- **Aggregates.** An aggregate in the HAVING of a subquery is no aggregate in the WHERE of the query.
- **Correlation.** The derived table sees only the items of FROM of its query, not the tables of other IN subqueries,
  EXISTS or SEMI JOINs (an unknown column there is a `ValueError`, as in DuckDB). Reading one of these items makes it a
  correlated subquery, refused as `"a correlated subquery"` (step 7g), also for an aggregate over such a column in
  HAVING, which DuckDB rejects.
- **Unchanged refusals:** several tables, an aggregate or an expression as output, ORDER BY and LIMIT in the subquery.
- **NULL.** The output of a grouped subquery is a group key, a column of a catalog table, which is never NULL, and an
  operand `x` that may be NULL is refused as before; so the anti join gives the rows of `NOT IN`.
- **TPC-H.** Q18 is now refused only for its unnamed output `sum(l_quantity)` in the outer SELECT list (step
  sql-unnamed-output-names names a computed output only through a column alias of a derived table); a test names
  that output at run time and compares Q18 and its parameter variants with DuckDB, interpreted and compiled.

## Consequences

**Positive:** no new concept: one rewrite of the tree reuses derived tables and semi joins; the graph and the plan show
the grouping of the subquery as a derived table.
**Negative:** a message about the subquery may name `unnamed_subquery`, which the user did not write; a grouped
subquery may have the alias of a table of the query, an ungrouped one still may not.

## Out of scope & deferred

- An aggregate or an expression as output, several tables in the subquery (the same rewrite would serve them).
- Correlated grouped subqueries (unnesting with aggregates, step 7g); NULL semantics of `NOT IN`.

## Alternatives rejected

- A subquery relation of its own in the graph: a second derived relation next to 7b's `DerivedTableNode`.
- Special cases for a grouped subquery in the lookup and in the construction of the semi joins instead of one rewrite.
- The alias of the subquery's table as the alias of the derived table: in Q18 it is also the alias of the query's
  `lineitem`.

<!-- notes below: skill never overwrites past this marker -->

### Notes from the design review (Fable, agy over quota, 2026-12-20)

- The derived table of an IN subquery saw the earlier IN and SEMI JOIN tables as an enclosing scope, so a name of
  theirs was refused as correlated; it now sees only the items of FROM, and such a name is a `ValueError`.
- `UnsupportedSQLError` gets no new attribute; the refusal of correlation names the IN subquery, not the column.
- Tests added for two grouped subqueries in one WHERE, `GROUP BY a, b` with duplicates on the build side, and the
  messages of a type mismatch and of unknown columns.
