# tpch-variants-everywhere — variants of TPC-H queries also change nested constants
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/442
---
## Context

[`tpch-parameter-variants`](../tpch-parameter-variants/DECISION.md) runs the TPC-H queries of
`TpchTest.FULL_QUERIES` with other constants. Its generator `parameter_variant` replaced only the constants of the
`WHERE` clause of the outermost `SELECT`, including subqueries inside that clause. The constants of Q7, Q8 and Q9 lie
in a derived table, those of Q15 in a common table expression (`WITH`), and Q11's fraction lies in a `HAVING`; their
variants were the same as the original query or kept these constants. A string compared with a column was drawn from
the first table of the whole query that has a column of that name, which is wrong for a column of a derived table.

## Decision

- **Every `WHERE` and `HAVING`.** `parameter_variant` replaces every constant that lies in a `WHERE` or a `HAVING`
  clause anywhere in the query: in the outermost query, in derived tables, in common table expressions and in
  subqueries. The rules stay those of `tpch-parameter-variants` (one shift for all dates, a few steps of the last digit
  for each number, strings drawn from the data). `HAVING` counts, as its constants are parameters of the query too,
  e.g. the least quantity of Q18 or the fraction of Q11. Constants outside these clauses stay, e.g. those of the
  outermost `SELECT` list, of a join condition after `ON` and of `GROUP BY`, `ORDER BY` and `LIMIT`, also of a
  subquery inside a `WHERE` (a literal counts if the nearest clause around it is a `WHERE` or a `HAVING`), and so do
  the numbers of an `INTERVAL`: sqlglot reads `INTERVAL 3 MONTH` with the string `'3'`, which stays anyway, and
  `INTERVAL (3) MONTH` with a number, which is left out on purpose.
- **Strings follow the column to its table.** sqlglot's scope analysis (`build_scope`) gives the tables, derived
  tables and common table expressions each `SELECT` reads. The column a string is compared with is looked up there,
  by its table name or alias if it has one, and in the enclosing query if none of them has it (a correlated
  subquery). A column that a derived table or a common table expression copies, possibly under another name, also
  one given by a list of column names after its alias (`AS d(color, k)`), is followed to the column of the table;
  for a column computed there, e.g. `extract(year FROM o_orderdate)`, or one that may come from a `*`, the string
  stays.
- **Equal strings, equal values.** Equal strings compared with the same column of a table get the same new value in
  one variant, as a query that names a constant twice means the same constant: Q7 names both of its nations twice,
  Q11 names its nation in the query and in the subquery of its `HAVING`.
- **Unit tests** on the generator's own small table cover a derived table, a common table expression, a `HAVING`, a
  renamed and a computed column, a list of column names, a `*`, an `INTERVAL`, a correlated subquery and equal
  strings. The TPC-H test checks that each query but Q9 and Q13 has a variant that differs from the query.

What varies now, per query of `FULL_QUERIES` (new in bold): Q1, Q3, Q4, Q5, Q6, Q10, Q12, Q14, Q16, Q18, Q19 and
Q21 as before; **Q7** its dates and nations, **Q8** its dates, part type and region, **Q11** its fraction and the
nation of its subquery (the same as the outer one), **Q15** its dates. Q9 and Q13 have only `LIKE` patterns, so their
variants stay equal to the query. With 18 queries and 3 variants each, the test runs 54 variants.

## Consequences

**Positive:** the variants of Q7, Q8, Q11 and Q15 now check the translator with other constants in derived tables,
common table expressions and subqueries; strings are drawn from the right column.
**Negative:** the generator is about 60 lines longer and relies on sqlglot's scope analysis. Q11's fraction moves
by steps of its last digit, 0.0000000001, which hardly changes its result; TPC-H scales it with the scale factor
instead.

## Out of scope & deferred

- Constants of `SELECT` lists and `ON` conditions, e.g. Q8's nation in its `CASE`, and `LIKE` patterns (Q9, Q13).
- The ranges of the TPC-H specification, e.g. for Q11's fraction.
- Columns that a derived table or a common table expression gives through `*` or a `UNION`: a string compared with
  them stays.
- Numbers that are arguments of a function, e.g. of `substring(c_phone, 1, 2)` in Q22, would move; Q22 is not in
  `FULL_QUERIES` yet, and the step that adds it decides how to keep them.

## Alternatives rejected

- **sqlglot's `qualify` and `lineage`**: they rewrite the text (quotes, aliases) before the constants are replaced,
  and are more machinery than looking up one column.
- **Each `WHERE` and `HAVING` node on its own**: a clause nested in another one, e.g. Q18's `HAVING` inside the `WHERE`
  of the query, would be changed twice.
- **Each string drawn on its own**: Q11 would compare the parts of one nation with the total of another.

<!-- notes below: skill never overwrites past this marker -->
