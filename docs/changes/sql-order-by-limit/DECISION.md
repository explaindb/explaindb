# sql-order-by-limit — ORDER BY and LIMIT from SQL
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/420
---
## Context

Q1, Q3, Q5 and Q10 of TPC-H end with `ORDER BY`, Q3 and Q10 also with `LIMIT`. The translator refuses both, so these
queries run only without them, and their rows can be compared with DuckDB only as a multiset. The operators `Sort`
and `Limit` exist; the query graph and the simple plan do not use them yet.

## Decision

- **Query graph.** `QueryGraph.of_query` takes keyword-only `order_by` (`SortKey`s of the operators, whose attribute
  is an **output name**) and `limit` (`int` or `None`). A sort key that names no output is a `ValueError`; the limit
  must be exactly an `int` (`bool` is a `TypeError`) and 0 or larger, as for the `Limit` operator. `str()` shows the
  sections `order by:` and `limit:` only when set.
- **Plan.** `simple_plan` puts a `Sort` and then a `Limit` above the map of computed outputs and below the `Project`:
  every output is a column there. A sort key reads the attribute of its output (`attribute_of`): a qualified column
  name, the text of an aggregate, or the output name of a computed output.
- **ORDER BY items**, resolved as DuckDB resolves them:
  - a **number** is the position of an output (also in parentheses, `(1)`); a number below 1 or above the number of
    outputs, also `-1` and `-0`, is a `ValueError`; a literal that is no integer (`1.5`, `1e0`, `'x'`, `NULL`) a
    `ValueError` (DuckDB: "ORDER BY non-integer literal has no effect"); sqlglot reads `+1` as the number 1, while
  DuckDB takes it as a constant that does not sort, so any order is DuckDB's, the sorted one included;
  - a **name** of an output is that output, also when a column of that name exists (`SELECT o.id AS total … ORDER BY
    total` sorts by `o.id`);
  - any other **expression** (a column, an aggregate, arithmetic) is translated and must equal the value of an output,
    e.g. `ORDER BY o.total` for the output `o.total AS t`, or `ORDER BY sum(o.total)` for `sum(o.total) AS s`.
- **Refused as `UnsupportedSQLError`** (DuckDB accepts them): an expression that is no output (DuckDB sorts by it
  although it is not shown), an output name inside an expression (`ORDER BY t * 2`), a constant expression (`ORDER BY
  1 + 0`, which has no effect), `ORDER BY ALL`, `NULLS FIRST`, `COLLATE`, `OFFSET`, `LIMIT … %` / `PERCENT`, `WITH
  TIES`, `FETCH FIRST`, and a limit that is no integer literal (`LIMIT 1.5`, `LIMIT '2'`, `LIMIT NULL`, `LIMIT 1 + 1`).
- **`ValueError`** (DuckDB rejects them): in a query that groups its rows, an ORDER BY expression with a column that
  is neither a group key nor inside an aggregate; `LIMIT -1` (unary minus on an integer literal other than 0;
  `LIMIT -0` is 0, as in DuckDB); a limit above 2⁶³ − 1, DuckDB's BIGINT.
- **NULL order.** DuckDB sorts NULL last, ascending and descending; sqlglot fills `nulls_first=False` for DuckDB, so an
  explicit `NULLS LAST` cannot be told apart from the default and is accepted. `Sort` puts `None` first when sorting
  descending, but no output is NULL yet except an aggregate over no row without GROUP BY, which is a single row.
- **Tests.** Rows are compared with DuckDB in their order, but only as far as the order is determined: the sequence
  of sort-key values must match exactly, rows with equal key values as multisets. Above a `LIMIT`, the rows with the
  last key value may be any of the tied rows, so only their key values are compared. TPC-H Q1, Q3, Q5, Q6, Q10 and
  Q19 run in full, interpreted and compiled, against DuckDB.

## Consequences

**Positive:** Q1, Q3, Q5 and Q10 translate as written and give DuckDB's rows in DuckDB's order; the helper
`without_order_and_limit` of the tests goes away.
**Negative:** sorting by a value that is not an output is refused; the sort is in memory and the limit does not
save work below it.

## Out of scope & deferred

- Sorting by a value that is not an output (a hidden column computed below the `Project`).
- `NULLS FIRST` and the NULL order of DESC (with NULL values, step 7b or later); `OFFSET`, `PERCENT`, `WITH TIES`.
- A top-n operator, which sorts only the best n rows.

## Alternatives rejected

- Letting sqlglot's `qualify` resolve ORDER BY numbers: it takes `ORDER BY 0` as the last output; DuckDB rejects it.
- Accepting `LIMIT 1.5` (DuckDB rounds it to 2): a non-integer limit hides mistakes and is not needed for TPC-H.
- Comparing ordered results as plain lists: tied rows may come in any order in DuckDB and here.

<!-- notes below: skill never overwrites past this marker -->

## Review notes (round 1)

- **`ORDER BY (total)`** is `ORDER BY total`, as in DuckDB, whose parser drops the parentheses around an item. sqlglot
  took `(total)` as the column `o.total`, which sorted by the wrong column or refused a valid query; the parentheses
  around every item are now removed before `qualify`.
- **`ORDER BY +N`** (also `+(1)`, `- +3`, `+-1`, `+1.5`): DuckDB takes a number after a unary plus as a constant,
  which does not sort. sqlglot drops the plus, so the tokens of the SQL text are read, and the item is refused as
  `UnsupportedSQLError`. This replaces the sentence of the Decision that `+1` is harmless: `+1 DESC` sorted, and `+0`,
  `+5` were a `ValueError`. Left as it is: `ORDER BY +NULL`, which DuckDB accepts, is a `ValueError`, as a `NULL`
  has no position in sqlglot's tree.
- **Error kinds of ORDER BY.** Every item is translated and the rules of grouping are checked over the outputs, HAVING
  and all items before the first item that is not translated is refused, so `ORDER BY o.total, count(*)`,
  `ORDER BY 'a' + 1` and an invalid `SELECT` list beside `ORDER BY 1 + 0` are a `ValueError`. Inside an expression, an
  output name stands for the value of its output (`c + o.id` with `o.customer_id AS c`), so its columns are checked,
  too; the expression is still refused.
- **Error kinds of LIMIT.** DuckDB computes the limit from any constant and casts it to BIGINT, rounding a DECIMAL half
  away from zero and a DOUBLE half to even. A `ValueError` now: a column or an aggregate in the limit, a constant that
  DuckDB rejects, a value that is negative (`-1.5`, `-0.5`, `2 - 3`, `'-1'`) or beyond a BIGINT (`1e30`) after
  rounding, a date, a string without a digit (`'abc'`). Every other limit that is no integer literal stays an
  `UnsupportedSQLError` (`-0.4`, `'1.5'`, `ALL`, `TRUE`). The unsupported forms of LIMIT are still refused before the
  tables are looked up, so an invalid ORDER BY beside `LIMIT 1.5` is refused for the LIMIT, as for `OFFSET`.
- **`WITH TIES`** (correction): DuckDB rejects it, so it is a `ValueError`; the Decision lists it wrongly under
  "Refused as `UnsupportedSQLError`" and under "Out of scope & deferred".
- **Test helper.** `assertSameRowsInSortOrder` takes the `limit` instead of a flag and relaxes the last run only if
  the LIMIT has cut the rows (DuckDB gives exactly `limit` rows); rows are tied if their sort keys are the same with
  the tolerance of the key comparison, and the other values of a run are compared as a multiset.

## Review notes (round 2)

- **A unary plus before any ORDER BY item**, not only before a number: DuckDB reads `+total` as an expression over the
  column `o.total`, not as the output `total`, and `+o.id` as an expression, too. sqlglot drops the plus, so
  `ORDER BY +total` sorted by the wrong column. The tokens of the SQL text are now read item by item (the items of
  the ORDER BY outside parentheses, split at the commas outside parentheses), and every item after a unary plus is
  refused as `UnsupportedSQLError` (construct "a unary plus in ORDER BY"), after the other items have been checked.
  This needs no position of a node, so `ORDER BY .5` (no position in sqlglot's tree) no longer crashes but is a
  `ValueError`, as in DuckDB, and `ORDER BY +NULL`, which DuckDB accepts, is now refused instead of a `ValueError`.
  Left as it is: `ORDER BY +id` in a query grouped by another column and `ORDER BY +n.name` (DuckDB has no `+` of a
  VARCHAR) are refused as `UnsupportedSQLError`, although DuckDB rejects them.
- **Rules of grouping for an item that is not translated.** When an ORDER BY expression is refused as a whole, e.g.
  the comparison `count(*) = 1`, its columns outside aggregates and its aggregates still enter the check of grouping,
  so `SELECT o.id … ORDER BY count(*) = 1` is a `ValueError`, as in DuckDB. Left as it is: an aggregate that is itself
  not translated (e.g. `count(n.*)`) inside such an expression is refused before the check.
- **String limits.** DuckDB casts a string limit to BIGINT: ASCII digits with an optional sign, decimal point and
  exponent, single underscores between digits and ASCII whitespace around, rounded half away from zero
  (checked in DuckDB 1.1.3: `'1.5'` is 2, `'2.5'` is 3, `'-0.4'` is 0, `'-0.5'` is -1), and `'0x…'`, `'0b…'`
  without sign or whitespace. So `'-1.5'`, `'-0.6'`, `'-1e0'` (negative), `'1e30'` (beyond BIGINT), `'1abc'`,
  `'1.5abc'`, `'٣'`, `'2024-01-01'`, `'1 2'` are a `ValueError`; `'1.5'` is accepted by DuckDB (not rejected, as the
  review assumed) and stays an `UnsupportedSQLError`, as do the hexadecimal and binary strings, which are not computed.
