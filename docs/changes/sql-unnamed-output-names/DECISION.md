# sql-unnamed-output-names — column aliases name computed outputs of a derived table
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/437
---
## Context

TPC-H Q13 was refused with "a computed output without a name": its derived table `(SELECT c_custkey,
count(o_orderkey) FROM … GROUP BY c_custkey) AS c_orders (c_custkey, c_count)` names the count only through its column
aliases. Column aliases of a derived table were already translated (they rename the first columns, step 7b), but the
check before the lookup refused every computed output without `AS`, also one that a column alias names.

DuckDB 1.1.3 (checked): `(SELECT a, count(b) FROM t GROUP BY a) d(x, n)` has the columns `x`, `n`; with `d(x)` the
second column is `count(b)`; at the top level, `SELECT a, count(b) …` names the second output `count(b)`; more aliases
than outputs is a Binder Error; `(SELECT count(b), a …) d(a)` has the columns `a`, `a_1`.

## Decision

- A computed output without a name of a derived table is accepted when a column alias names it, i.e. when the derived
  table has more column aliases than its position and no `*` stands before it (a `*` stands for an unknown number of
  columns, so the aliases are counted only up to it). Inside the query graph of the derived table it keeps the name that
  sqlglot gives it (`_col_1`), as the single value of a scalar subquery already does; the derived table's column gets
  the alias, and the plan maps outputs to columns by position.
- Everything else stays as it was: a computed output without a name at the top level, or in a derived table without
  an alias for it, is refused (`UnsupportedSQLError`), as DuckDB's names, e.g. `count(b)`, are no valid names here.

## Consequences

**Positive:** TPC-H Q13 translates fully and returns DuckDB's rows, interpreted and compiled; the workaround test over
its inner block is gone.
**Negative:** the inner output shows sqlglot's name `_col_1` when the graph is printed. An inner output that is
literally named like sqlglot's name for an unnamed output at another position, e.g. `o.id AS _col_1` next to an
unnamed `count(*)` at position 1, is refused as a duplicate output name, which DuckDB accepts.

## Out of scope & deferred

- Computed outputs without a name at the top level, and in a derived table without an alias for them: DuckDB names
  them by their text, which needs quoted names.
- DuckDB's renaming of duplicate column names of a derived table (`a_1`); still refused.

## Alternatives rejected

- Writing `AS <alias>` onto the inner output before the translation: inside the derived table's query the alias could
  then be read as an output name, e.g. in `GROUP BY`, which DuckDB does not do, and it could clash with another output.
- Renaming the inner outputs to the aliases after the translation: only changes how the graph is printed, more code.

<!-- notes below: skill never overwrites past this marker -->
