# sql-with — WITH: common table expressions as derived tables
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/438
---
## Context

TPC-H Q15 names a query with `WITH revenue AS (SELECT … GROUP BY …)` and reads it twice: in FROM and in the scalar
subquery `(SELECT max(total_revenue) FROM revenue)`. The translator refused every WITH. Derived tables (step 7b) and
scalar subqueries (7c) already translate everything else Q15 needs.

## Decision

- **Inlining.** Right after parsing, `_inline_common_table_expressions` replaces every reference to a common table
  expression (CTE) of the WITH at the start of the statement by the derived table `(SELECT …) AS name`, anywhere in
  the statement: in FROM, in subqueries, in derived tables and in other CTEs. The rest of the translation is that of
  derived tables, unchanged: each reference is a `DerivedTableNode` with a graph of its own, so a CTE read twice is
  computed twice.
- **As in DuckDB 1.1.3** (each checked by running it): DuckDB binds the query of a CTE where it is read, like a
  derived table (a CTE that reads a table around its reference is correlated in DuckDB, too), so inlining gives the
  same rows; `MATERIALIZED` and `NOT MATERIALIZED` change nothing in the rows and are accepted.
  - A reference is a table name without a namespace, in any case, also quoted (`"R"` reads `r`); so a CTE hides a
    table of its name, and `shop.orders` reads the table.
  - The column aliases of the definition, `WITH r(a, b) AS …`, rename the first outputs; those of a reference,
    `FROM r AS q(x)`, rename the first columns, the rest keep the definition's. More aliases than columns is a
    `ValueError`, as for a derived table.
  - A CTE may read the others of its WITH, also later ones (DuckDB accepts `WITH s AS (… FROM r), r AS (…)`); each is
    inlined when it is first read.
  - A CTE that is never read is not translated, also if it is invalid, as DuckDB does not bind it.
- **`ValueError`, as DuckDB rejects them:** two CTEs of one name (in any case); a circular reference, a CTE that
  reads itself, also through others (DuckDB: "Circular reference to CTE", also when a table of that name exists).
  A repeated alias, a name hidden by an alias and too many column aliases fail as for derived tables.
- **Refused (`UnsupportedSQLError`), DuckDB accepts them:** `WITH RECURSIVE` (also over a query that does not read
  itself); a WITH inside a subquery, a derived table or a CTE ("WITH inside a subquery"), which needs scopes in which
  an inner name hides an outer one; a reference with another argument than column aliases, e.g. TABLESAMPLE or a join
  in parentheses, stays a table and is refused for that argument, as on a table; everything a derived table refuses
  (ORDER BY or LIMIT, an unnamed computed output, two outputs of one name, a correlated query).
- **Tests.** Graphs, refusals and errors of the translator; shop queries with WITH against DuckDB in both modes (the
  Q15 shape, a self join with column aliases, a CTE that reads a later one hiding a table); TPC-H Q15 joins
  `TpchTest.FULL_QUERIES`, so it runs in full against DuckDB, interpreted and compiled. Its parameter variants are
  the query itself: `parameter_variant` changes the constants of the outer WHERE only, and Q15 has none there.

## Consequences

**Positive:** Q15 translates as written and returns DuckDB's rows in DuckDB's order; the graph shows each use of a CTE
with its query, and the change is one function before the existing checks.
**Negative:** a CTE read n times is computed n times; a WITH inside a subquery is refused.

## Out of scope & deferred

- Computing a CTE once and sharing its rows between its references (a plan with a shared subplan).
- WITH RECURSIVE; WITH inside subqueries.

## Alternatives rejected

- **A node for a CTE shared by its references:** a new kind of node and plan sharing, which Q15 does not need; the
  rows are the same.
- **Scoped inlining of nested WITH:** needs the replacement to respect inner definitions that hide outer ones; no
  TPC-H query needs it.
- **Refusing a reference to a later CTE:** DuckDB accepts it, and inlining on first read supports it at no cost.

<!-- notes below: skill never overwrites past this marker -->

### Notes from the design review (Fable, as agy was over its quota) (2026-12-20)

- A CTE that reads a column of the query around its reference is refused, also inside EXISTS, never translated
  wrongly; tests for it, for a repeated reference (`FROM r, r`), a name hidden by an alias, too many column aliases of
  a reference and a nested WITH that redefines an outer name were added.
- A reference with another argument (TABLESAMPLE, a join in parentheses) stays a table, so it is refused for the same
  construct as on a table ("explicit JOIN", "TABLESAMPLE").

### Notes from the code review (2026-12-20)

- A WITH inside a CTE that defines its name again (`WITH r AS (SELECT * FROM (WITH r AS (…) SELECT * FROM r) d) …`)
  was taken for a circular reference, a `ValueError`; a WITH inside the statement or inside a CTE that is read is now
  refused before any reference is inlined.
- `parameter_variant` varies only the outer WHERE, so the variants of Q7, Q8, Q9 and Q15 are the queries themselves;
  varying the constants of every SELECT is left to a change of the variants of its own.
