# sql-group-by-aggregates — GROUP BY, HAVING and aggregates from SQL
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/419
---
## Context

Most TPC-H queries aggregate: Q1 groups `lineitem` by two columns and computes sums, averages and `count(*)`, Q3,
Q5 and Q10 sum the revenue per group, Q6 and Q19 sum it over all rows. The `GroupBy` operator computes sums and
averages with DuckDB's types since MR `group-by-duckdb-types`, and the SQL translator turns arithmetic over columns
into expression trees since MR `sql-computed-outputs`. The translator still refuses GROUP BY, HAVING and every
aggregate function. This MR translates them into the query graph and the simple plan. ORDER BY and LIMIT follow in
MR `sql-order-by-limit`.

## Decision

- **`AggregateCall(function, argument)`** is a new `Value` of the expression trees: `count`, `sum`, `avg`, `min` or
  `max` over a value, or `count(*)` with the argument `None`. `AggregateFunction` moves from the operators to the
  expressions, and the operators import it from there. Its text is SQL, e.g. `sum(l.l_extendedprice * (1 -
  l.l_discount))` or `count(*)`, and is the name of the aggregate's column after the grouping: evaluating or
  compiling it reads that column of the row, so arithmetic and comparisons over aggregates work above the grouping
  as over any column. Two calls are equal if function and argument are equal. An aggregate inside the argument is a
  `ValueError`, as in DuckDB.
- **Query graph.** `QueryGraph.of_query` gets the keyword-only parameters `group_by` (qualified columns) and `having`
  (conjuncts), both empty by default, and derives `aggregates` (each call once, by its text, in the order of the
  outputs, then of HAVING) and `is_aggregated` (GROUP BY, an aggregate or HAVING). It checks what DuckDB checks: in
  an aggregated query every column outside an aggregate, in the outputs and in HAVING, is a group key; no filter
  and no join predicate holds an aggregate. It also refuses a group key that repeats and two different aggregates
  with the same text. `str(graph)` shows the sections `group by:` and `having:` only when set.
- **Translation.** GROUP BY lists columns; sqlglot resolves an ordinal (`GROUP BY 1`) and an output name to the
  column, as DuckDB does, and a key that repeats is kept once. HAVING becomes conjuncts as WHERE does, aliases
  included. `count(*)`, `count()`, `count(x)`, `sum`, `avg`, `min` and `max` are translated over any value the
  translation knows (a column, a constant, arithmetic), also inside arithmetic (`sum(a) / count(*)`) and in
  comparisons of HAVING.
- **Errors as in DuckDB.** A `ValueError` for: an aggregate in WHERE or GROUP BY, a nested aggregate, a column that
  is neither a group key nor inside an aggregate (also in HAVING, also with HAVING but without GROUP BY), `sum` or
  `avg` of a VARCHAR or a DATE, `count` with two arguments, a GROUP BY ordinal out of range.
- **Refused (`UnsupportedSQLError`):** DISTINCT, FILTER and ORDER BY inside an aggregate, `count(n.*)`, window
  functions, GROUP BY ALL, ROLLUP, CUBE, GROUPING SETS, `GROUP BY ()`, an expression as a group key, other aggregate
  functions (e.g. `stddev`), two aggregates that are written alike but differ (`sum(1.0)` and `sum(1e0)`), and as
  before an unnamed computed output, now also an unnamed aggregate (DuckDB names `count(*)` `count_star()`).
- **Plan.** `simple_plan` builds, above the joins: a `Map` that computes every aggregate argument that is no plain
  column, named by its text; a `GroupBy` on the group keys with one `Aggregate` per aggregate of the graph; one
  `Filter` per HAVING conjunct; a `Map` for every output that is neither a column nor an aggregate; `Project` and
  `Collect`. Names cannot clash: qualified columns have a dot, aggregates parentheses, outputs neither. A query
  without aggregation gets the same plan as before.
- **Comparisons with an aggregate** follow DuckDB's rule for computed values: a DECIMAL meets a DOUBLE as a DOUBLE,
  as for arithmetic (`arithmetic.compare`).
- **Tests.** Shop queries and the TPC-H queries Q1, Q3, Q5, Q6, Q10 and Q19 are compared with DuckDB in both modes,
  as multisets of rows: every value has DuckDB's type, a `Decimal` its scale, a sum of integers is an `int`, of
  DECIMAL(15,2) a DECIMAL(38,2); an average is a DOUBLE and is compared up to the relative tolerance `REL_TOL`.
  Q1, Q3, Q5 and Q10 are compared without ORDER BY and LIMIT; Q6 and Q19 translate in full.

## Consequences

**Positive:** six TPC-H queries run with their aggregation, interpreted and compiled, and agree with DuckDB; Q6 and
Q19 run unchanged from DuckDB's text.
**Negative:** NULL is not modelled: an aggregate over no row is `None`, and arithmetic or a comparison over it (e.g.
`HAVING sum(x) > 1` or `sum(x) / count(*)` over an empty input without GROUP BY) raises a `TypeError` where DuckDB
gives NULL.

## Out of scope & deferred

- ORDER BY and LIMIT (MR `sql-order-by-limit`).
- DISTINCT aggregates, FILTER, grouping sets, expressions as group keys, window functions, other aggregate
  functions; DuckDB's names of unnamed outputs.
- NULL semantics of aggregates over empty groups in arithmetic and comparisons.

## Alternatives rejected

- Aggregates as placeholder columns (`agg_1`) in the outputs: the graph would no longer show what is computed, and
  HAVING would need the same placeholders.
- Group keys as expressions: TPC-H groups by columns only; an expression key needs a map below the grouping and a
  rule for matching it in SELECT.
- A `ValueError` for two different aggregates written alike: DuckDB accepts the query, so it is valid SQL that is
  not supported.

<!-- notes below: skill never overwrites past this marker -->

### Review notes (round 1)

- **NULL of an aggregate over no row.** Without GROUP BY, `sum`, `avg`, `min` and `max` over no row are `None`.
  As in DuckDB, arithmetic with a `None` operand gives `None` (`arithmetic.add` … `neg`), and a comparison with
  `None` is false (`arithmetic.compare`), so the `Filter` of HAVING drops the row; this replaces the `TypeError` of
  the consequences above. Full three-valued logic is not modelled: `NOT` over such a comparison would be true, where
  DuckDB's is NULL, so the translator refuses `NOT` over `sum`, `avg`, `min` or `max` in HAVING without GROUP BY.
- **Arguments written alike.** Two different aggregate arguments with the same text (`1.0` and `1e0`, a DECIMAL and a
  DOUBLE) get their own columns in the map below the grouping, the second with the suffix `#2`.
- **HAVING names.** In HAVING, a name that is both a column and an output name is the column, as in DuckDB (sqlglot
  would take the output); the translator writes the table before it ahead of `qualify`.
- **Checks after `qualify`.** An aggregate that a GROUP BY number or an output name brings into GROUP BY or WHERE is a
  `ValueError`, as is `GROUP BY -1`, `sum(n.*)` (also `avg`, `min`, `max`) and `count`, `sum` or `avg` in date
  arithmetic.
- **Known difference.** sqlglot reads `GROUP BY +1` as `GROUP BY 1`; DuckDB groups by the constant then.

### Review notes (round 2)

- **LIKE over NULL.** `Like` over a `None` value is false, interpreted and compiled, as a comparison with `None` is;
  DuckDB's `NULL LIKE …` is NULL and keeps no row. From SQL, no `None` reaches `Like` yet: columns are not nullable,
  and LIKE over an aggregate is refused.
- **`min` and `max` of a string literal** are a VARCHAR in DuckDB, so in date arithmetic they count as a string, not
  as a string literal that DuckDB would cast: `DATE '2024-01-01' - min('2024-01-01')` is a `ValueError`, as DuckDB
  rejects it (it raised a `TypeError` with the string literal on the left).
- **HAVING alone.** HAVING without GROUP BY and without an aggregate does not group, as in DuckDB:
  `SELECT 1 AS one FROM orders o HAVING 1 = 1` gives one row per row of `orders`. `is_aggregated` is true only for
  GROUP BY or an aggregate; the simple plan puts the conjuncts of such a HAVING as filters above the joins. As in
  DuckDB, every column outside an aggregate must still be a group key, so the outputs and HAVING are constant.
- **Output names inside an aggregate.** `sum(t)`, where `t` is an output name and no column of any relation, is a
  `ValueError` (`Referenced column "t" not found in FROM clause`), as in DuckDB; sqlglot's `qualify` would put in
  the output.
