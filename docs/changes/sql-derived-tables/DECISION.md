# sql-derived-tables — Derived tables in FROM and extract(year …)
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/430
---
## Context

Step 7b of the optimizer roadmap. TPC-H Q7, Q8 and Q9 read a query in FROM, a derived table:
`SELECT … FROM (SELECT … ) AS shipping GROUP BY … ORDER BY …`, and all three compute the year of a date with
`extract(year FROM …)` in it (Q13 and Q22 have derived tables, too, but need an outer join and EXISTS first). The
translator refuses every subquery, and the query graph has only nodes of tables. Q8 also needs CASE, which step
7a-4 adds in parallel.

## Decision

- **Query graph.** A new node `DerivedTableNode(name, sql_alias, query, columns, filters)`: `query` is the
  `QueryGraph` of the inner query, `columns` the names the outer query reads, one per output of `query`. Both node
  classes have `check_column`; `QueryGraph.nodes` holds either (`Node`). Relation names are unique in the whole query,
  inner queries included (`of_query` checks it), so the plan of a derived table can name its columns after it.
  `str(graph)` shows a derived node as `0 t: (subquery) AS t(a, b)` with the inner graph indented below `subquery:`.
- **Translation.** Every SELECT, the query and each derived table, passes the checks before the lookup. A derived
  table is translated by the same translation of one SELECT (recursively, on a copy), then replaced in the outer tree
  by a placeholder table in the namespace `"derived table"` (with a space, so no namespace of the catalog), whose
  columns sqlglot finds in the schema it qualifies with; so the outer SELECT is translated exactly as one over tables.
  The items of a FROM clause get their names before the relations of their derived tables: in
  `FROM (SELECT t.id FROM nation t) t` the outer `t` keeps its name and the inner one becomes `t_1`.
- **Columns as in DuckDB.** The columns are the outputs of the inner query, in order; column aliases `AS t(a, b)`
  rename the first of them (`AS t(a)` over two outputs gives `a` and the second output's name). More aliases than
  outputs is a `ValueError`, as in DuckDB.
- **Types of derived columns** for the checks of the outer query (kinds in comparisons, LIKE, `sum`, date
  arithmetic): a column keeps its catalog type, a constant is INT, VARCHAR or DATE, `extract` and `count` INT, `min`
  and `max` the type of their argument; any other output (arithmetic, `sum`, `avg`, a DECIMAL or DOUBLE constant) is a
  number whose DuckDB type the catalog cannot name. As an operand of date arithmetic, `extract`, `count`, `sum` and
  `avg` are BIGINT, HUGEINT, DECIMAL or DOUBLE, which DuckDB never adds to a date (a `ValueError`), while arithmetic
  may be an INTEGER, which DuckDB adds (refused as date arithmetic, as before).
- **Refused (`UnsupportedSQLError`), DuckDB accepts them:** a derived table without a name (DuckDB calls it
  `unnamed_subquery`), in two pairs of parentheses, with TABLESAMPLE, with ORDER BY or LIMIT (also FETCH) inside;
  LATERAL; a **correlated** derived table, one that reads an earlier item of an enclosing FROM, which DuckDB reads as
  LATERAL: a column `x.c` whose `x` is no alias of the inner FROM but of such an item with a column `c`, or an
  unqualified `c` that no inner relation has and exactly one relation of the innermost enclosing SELECT that has a
  `c` has — also when an inner output is named `c`, as DuckDB then reads the outer column; two columns of a derived
  table with the same name (DuckDB renames the second `a_1`); an unnamed computed output inside a derived table, as
  in any SELECT list; a column alias that does not match `[a-z_][a-z0-9_]*`; a join edge between a computed number
  of a derived table and a DECIMAL column or another computed number, as the number may be a `float` (DOUBLE) and
  the hash table compares a `float` and a `Decimal` exactly, where DuckDB compares two DOUBLEs.
- **`ValueError`, as DuckDB rejects them:** a reference to a later item of FROM, an outer reference to an alias of
  the inner query, an unknown column of an outer relation, an unqualified column of two outer relations (ambiguous),
  a repeated alias, more column aliases than outputs.
- **`extract(year FROM date)`** with the units `year`, `years`, `y`, `yr` and `yrs` in any case, as a word or a
  string, as DuckDB reads them. Over a column or an aggregate it is the new expression `ExtractYear(operand)` (an
  `int`, DuckDB's BIGINT; `None` for `None`, e.g. `min` over no row; compiled as a conditional over the operand);
  over a date literal it is folded into an `int`. Any other unit is an `UnsupportedSQLError` before the lookup, as are
  `year()` and `date_part()`; an operand that is no date (a number, a VARCHAR, a string literal) a `ValueError`.
- **Plan.** `simple_plan` is `Collect(Project(_rows(graph)))`, where `_rows` is the plan below the projection (joins,
  grouping, HAVING, computed outputs, sort, limit). A derived table takes the place of a scan: `_rows` of its query,
  a `Map` that copies every output into the qualified name of its column (`shipping.volume = volume`,
  `per.customers = count(*)`), a `Project` on these names, then its filters. It is joined like a relation: it probes
  when it comes first in FROM, else it builds. Interpreted and compiled.
- **Tests.** Shop queries with derived tables and `extract` compared with DuckDB in both modes (the Q7 shape, a
  derived table on either side of a join, two derived tables, nesting, column aliases, NULL of `extract` over `min`
  of no row); graphs, refusals and errors of the translator; `DerivedTableNode` and `ExtractYear` on their own. TPC-H
  Q7 and Q9 run in full against DuckDB, interpreted and compiled; Q8 is now refused for CASE.

## Consequences

**Positive:** Q7 and Q9 translate as written and give DuckDB's rows in DuckDB's order; the graph of a query with a
derived table shows the inner query as it is written, and a later rewrite can merge it into the outer one.
**Negative:** a derived table is computed in full before the outer query reads it; conditions of the outer query on
its columns are not pushed into it. Date arithmetic with a computed number of a derived table is refused, also where
DuckDB rejects it (a DECIMAL); a correlated derived table with an aggregate, which DuckDB rejects ("LATERAL join
cannot contain aggregates"), is refused as unsupported, too.

## Out of scope & deferred

- Correlated and LATERAL derived tables (unnesting, a later step); WITH (Q15), which can reuse the derived tables.
- A derived table without a name, ORDER BY or LIMIT in a derived table, DuckDB's renaming of duplicate columns.
- Other parts of a date (`month`, `decade`, …), `year()` and `date_part()`.
- Merging a derived table into the outer query and pushing conditions into it (rewrites of a later step).

## Alternatives rejected

- **Merging the inner query into the outer one** while translating: needs expressions as group keys (`GROUP BY
  extract(year FROM …)`), is valid only for an inner query without grouping, and hides the derived table from the
  students; a rewrite can do it on the graph later.
- **A `TableSchema` for a derived table:** it needs a primary key and a namespace that do not exist and cannot name
  DOUBLE or HUGEINT; a node of its own says what it is.
- **Qualifying the whole tree at once with sqlglot:** sqlglot would resolve inner columns against the outer FROM
  (correlation) without telling, and the checks and relations of the translation are built for one SELECT.
- **A rename operator:** `Map` and `Project` rename already and show it in `dump()`.

<!-- notes below: skill never overwrites past this marker -->

### Notes from the design review by agy (2026-12-20)

- The correlation check does not exempt inner output names: DuckDB reads `customer_id` in
  `orders o, (SELECT n.id AS customer_id FROM nation n WHERE customer_id = 1) t` from `orders` (checked in DuckDB
  1.1.3). It checks that the outer relation has the column (`o.no_such` stays a `ValueError`) and leaves an
  unqualified column of two outer relations to sqlglot (ambiguous, a `ValueError`). It runs after the derived tables
  of the SELECT are replaced by placeholders, so their columns are not checked twice.
- `extract` is a BIGINT, which DuckDB never adds to a date: `o.order_date + extract(year FROM …)` is a `ValueError`,
  not refused as date arithmetic.
- LATERAL is refused before the subqueries, so `LATERAL (…)` is named as such; the unit of `extract` is checked
  before the lookup, with the other functions.

### Notes from the code review and the diff review by agy (2026-12-20)

- In GROUP BY and in HAVING (outside of an aggregate), DuckDB reads an output name of the derived table before a
  column of the outer FROM; the correlation check now does so, too, and such a query translates.
- `o.customer_id` over an inner `nation o`, which has no such column, reads the outer `orders o` in DuckDB: refused as
  correlated, no longer a `ValueError`.
- `extract(year FROM DATE '…')` is folded into an `int`; the kind of a derived column for date arithmetic is taken
  from the output as written in the qualified SELECT list (stars expanded), so it stays a BIGINT (a `ValueError` in
  `date + t.y`). Arithmetic over it, e.g. `o.id + extract(…)`, is refused as date arithmetic, as all arithmetic of
  a derived table is (see Consequences).
- A join edge between a computed number of a derived table (possibly a `float`) and a DECIMAL is refused, see above.
- `DerivedTableNode` checks itself that no relation of its query has its name.
