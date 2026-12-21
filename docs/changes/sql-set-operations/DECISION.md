# sql-set-operations — UNION, EXCEPT and INTERSECT, each with and without ALL
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/466
---
## Context

`UNION` is Entry level SQL-92 and, with `EXCEPT` and `INTERSECT`, the textbook example of relational algebra on
sets and on bags. The translator refused every set operation. The SQL-92 gap report lists them as the next step.

## Decision

- **A set operation is the query of a derived table.** Right after the common table expressions are inlined,
  `_wrap_set_operations` turns the set operation of the statement into `SELECT * FROM (A UNION B) AS
  unnamed_subquery ORDER BY … LIMIT …` (DuckDB's name for a derived table without one); so does a set operation of a
  scalar subquery or of `x IN (…)`. A set operation in a derived table or in a common table expression already is
  one. Everything around it (ORDER BY, LIMIT, IN as a semi join, scalar subqueries, WITH) stays as it is.
- **Query graph.** `SetOperation(operator, all, left, right, left_zeros, right_zeros)`: each side is the graph of a
  SELECT or another set operation; `DerivedTableNode.query` is a graph or a set operation. The outputs of the first
  SELECT name the columns. The graph text shows the operator and the numbered sides below `subquery:`.
- **As in DuckDB 1.1.3** (each checked by running it): INTERSECT binds tighter than UNION and EXCEPT, which go from
  left to right; parentheses group. Without ALL the result holds each different row once; with ALL a row that the
  left side has `l` times and the right side `r` times comes `l + r` times out of UNION ALL, `max(0, l - r)` times out
  of EXCEPT ALL and `min(l, r)` times out of INTERSECT ALL. NULL equals NULL and NaN equals NaN; of `-0.0` and `0.0`
  the first row is kept. Each set operation gives a column the common type of its two sides: INTEGER with DECIMAL is
  a DECIMAL of the larger scale, anything with a DOUBLE a DOUBLE (`_common_number_type`, as for CASE). A side of
  another type is converted by adding a zero of the common type (`left_zeros`, `right_zeros`) in the plan, above the
  side, so DISTINCT and the comparisons of an inner set operation still see the values of their own type, as in
  DuckDB. ORDER BY and LIMIT after the last SELECT apply to the whole set operation; so do ORDER BY and LIMIT inside
  or after the parentheses that enclose the statement's whole set operation, at any depth, e.g. `(A UNION B ORDER BY
  1) LIMIT 2` or `((A UNION B) ORDER BY 1) LIMIT 2`, if each clause stands at one depth only. ORDER BY reads a column
  by its number or by the name the first SELECT gives it. An output of the first SELECT without a name gets DuckDB's
  name, e.g. `count_star()`.
- **Plan.** Each SELECT is planned as the query of a derived table (its plan, a `Map` to the qualified column names,
  maybe with the conversion, a `Project`). New operators, interpreted and compiled: `UnionAll` (the rows of the left
  child, then those of the right child; compiled, the parent's code stands twice) and `ExceptAll` and `IntersectAll`
  (the right child counts each row in a hash table, keyed as a group of `GroupBy`; each left row takes one count).
  `UNION` is a `GroupBy` without aggregates on all columns above `UnionAll`; `EXCEPT` and `INTERSECT` are the ALL
  operator over a `GroupBy` on the left side (each different left row once, kept if the right side has no equal row,
  or one). Plan JSON writes and reads the three operators; the Rust port has no plan JSON reader yet.
- **`ValueError`, as DuckDB rejects them:** sides with different numbers of columns, also after `*` is expanded; a
  number and a date in one column; `UNION CORRESPONDING` (sqlglot reads it as BY NAME of the kind INNER) and any side
  or kind of a set operation; more than one column in `x IN (A UNION B)`; more than one row of a scalar subquery
  `(A UNION B)`; ORDER BY a number out of range. A common table expression that reads itself is a circular reference
  as before (DuckDB also rejects it without RECURSIVE).
- **Refused (`UnsupportedSQLError`), DuckDB accepts them:** `UNION BY NAME`; a set operation inside EXISTS; ORDER
  BY, LIMIT or OFFSET inside a set operation (`(SELECT … LIMIT 1) UNION …`) or of a set operation inside a derived
  table; ORDER BY or LIMIT both inside and outside of the parentheses around the statement's set operation; OFFSET;
  ORDER BY a qualified column, a name of a later SELECT (also if the first SELECT has `*`, whose columns are not
  known yet) or a column under an alias, or an expression
  (DuckDB resolves them in the SELECTs); a string next to a number or a date in one column (DuckDB casts both to
  VARCHAR); everything a derived table refuses in a SELECT of a set operation (EXISTS and scalar subqueries inside it,
  correlation, ORDER BY or LIMIT); two columns of one name in the first SELECT; a computed output without a name in
  the first SELECT of a derived table's set operation, unless a column alias names it.
- **Tests.** A table of shop queries against DuckDB in every mode (interpreted and compiled, each with and without
  `semi_join_reduction`): every operator with and without ALL, duplicates, NULLs of outer joins, empty sides,
  three-way combinations and precedence, type conversions also of nested set operations, ORDER BY/LIMIT, set
  operations in derived tables, WITH, IN, NOT IN and scalar subqueries, SELECTs with joins, grouping and DISTINCT;
  column names; graphs, refusals and errors of the translator; `SetOperation`; the operators over NULL, NaN and empty
  inputs; plan JSON.

## Consequences

**Positive:** set operations work wherever a query is translated, with one new graph structure, two operator
families and no change to the planning of ordinary queries; the plan shows the textbook equivalences (UNION is a
grouping over UNION ALL, EXCEPT and INTERSECT count).
**Negative:** the statement's set operation shows up as the derived table `unnamed_subquery` in the graph and the
plan; a common table expression read twice computes its set operation twice; the cost-based enumerators still read
only the join graph of one query.

## Out of scope & deferred

- `UNION BY NAME`, ORDER BY/LIMIT inside a set operation, ORDER BY names of later SELECTs or expressions, OFFSET.
- Mixing strings with numbers or dates (needs casts to VARCHAR), NULL and boolean outputs (not translated yet); a
  column that is always NULL on one side (DuckDB gives it the type of the other side) is refused.
- EXISTS over a set operation, and EXISTS or scalar subqueries inside a SELECT of a set operation.
- A sort-based set operation.

## Alternatives rejected

- **A set-operation root above `QueryGraph` as the result of `sql_to_query_graph`:** every caller would change, and
  ORDER BY, LIMIT, IN and scalar subqueries would need a second home; as a derived table they work unchanged.
- **Converting each SELECT's outputs to the type of the whole set operation:** DuckDB types each set operation from
  its two sides, so a DISTINCT or an EXCEPT below a DOUBLE column must compare the exact INTEGER or DECIMAL values.
- **EXCEPT and INTERSECT as anti and semi joins on all columns:** hash joins of SQL do not match NULL with NULL, and
  the ALL forms need counts.
- **`GroupBy` above `ExceptAll` for EXCEPT:** wrong for `{1, 1} EXCEPT {1}`, which is empty.
- **Two merge requests (UNION, then EXCEPT and INTERSECT):** the shared part (rewrite, graph, types, tests) is most of
  the change; the counting operators are small.

<!-- notes below: skill never overwrites past this marker -->

### Notes from the design review (Fable, as agy was over its quota) (2026-12-21)

- Conversions to a common type are applied per set operation in the plan, not inside the SELECTs: converting
  inside would let a DISTINCT or an EXCEPT compare DOUBLEs where DuckDB compares exact values.
- Parentheses around the statement's set operation may carry its ORDER BY and LIMIT; modifiers on inner parentheses
  or inner set operations are refused.
- Only the first SELECT names columns: the outputs of later SELECTs (and of the first SELECT of an IN or scalar
  subquery) get internal names, so a repeated name or a constant there is no error.
- CORRESPONDING is detected by the kind that sqlglot gives it, not by the tokens.
- A column of a set operation may be NULL exactly when its operator lets a NULL row through (either side of UNION,
  the left of EXCEPT, both of INTERSECT).
- The claim that DuckDB reads a self-reading CTE with UNION ALL as recursive without RECURSIVE was checked and is
  wrong in 1.1.3 ("Circular reference to CTE"), so the existing ValueError stays.
