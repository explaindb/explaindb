# sql-computed-outputs — Arithmetic over columns from SQL, computed outputs
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/418 (merged into the branch of !417; it reached main with !419)
---
## Context

TPC-H computes in its queries: Q6 sums `l_extendedprice * l_discount`, Q1, Q3, Q5, Q10 and Q19 sum
`l_extendedprice * (1 - l_discount)`, Q9 subtracts `ps_supplycost * l_quantity` from it. The SQL translator so far
folds arithmetic on constants only and refuses arithmetic over a column, in SELECT and in WHERE, and every output of
a query graph is a plain column. The expression trees (`Add`, `Sub`, `Mul`, `Div`, `Neg`) and the `Map` operator
already compute such arithmetic with DuckDB's types, interpreted and compiled. This MR connects them: SQL arithmetic
over columns becomes expression trees, in the conditions and as computed outputs. GROUP BY and aggregates follow in
the next MR (`sql-group-by-aggregates`), which builds on the outputs of this one.

## Decision

- **One translation of values.** `_expression` translates an operand of a comparison or an entry of the SELECT list:
  a column becomes a `QualifiedColumn`; a subtree without a column is folded into a `Constant` as before; `+ - * /`
  and unary minus over a column become `Add`, `Sub`, `Mul`, `Div` and `Neg`. Arithmetic is a number for the type
  checks of comparisons.
- **Types as in DuckDB.** Date arithmetic is checked first and stays an `UnsupportedSQLError` where DuckDB accepts
  it, now also with columns (`o.order_date + 1`, `o.order_date - o.order_date`); it needs a date type of the
  expression trees (step 7b). Arithmetic that DuckDB rejects is a `ValueError`: a date or a string in `* /` or under
  unary minus, a string in `+ -`, and date arithmetic with operands DuckDB does not accept (`o.order_date + o.total`).
- **Computed outputs.** `OutputColumn(name, value)`: the field `column` is renamed to `value` and may be any `Value`
  over qualified columns, also a constant. `str(graph)` prints `value AS name`, so plain columns print as before.
- **Output names as in DuckDB, or refused.** An output that is no column needs a name with `AS`: DuckDB names
  `o.total * 2` `(o.total * 2)`, which is no valid name here, and sqlglot's `_col_0` differs from DuckDB's, so the
  output is refused (`UnsupportedSQLError`). A column in parentheses keeps its name, as in DuckDB. A name that does
  not match `[a-z_][a-z0-9_]*` (a quoted alias with other characters) is valid SQL and therefore now an
  `UnsupportedSQLError`, no longer a `ValueError`. Two outputs with the same name are refused as before (DuckDB allows
  them); `QueryGraph.of_query` raises a `ValueError` for them.
- **Arithmetic in WHERE.** A conjunct with arithmetic goes where any conjunct goes: over one relation a filter, over
  two a join predicate, over three or more refused. It is never a join edge, also not `a.x = b.y + 0`: edges come
  only from equalities of two bare columns, as a hash join needs a column on each side.
- **Plan.** `simple_plan` puts a `Map` below the `Project` that computes every output that is no plain column, under
  the output's name. The `Project` keeps the plain columns by their qualified names and the computed outputs by their
  names, each once, in the order of the SELECT list. Names cannot clash: qualified names have a dot, output names
  never. A query without computed outputs gets the same plan as before.
- **Tests.** `typed_rows` compares a `Decimal` also by its scale (`1.50` is not `1.5`), so results are compared with
  DuckDB's in value, type and scale. The test helper `spj_part` keeps arithmetic outputs of TPC-H: an output with
  arithmetic over columns, and the arithmetic argument of an aggregate under the aggregate's name; other expressions
  (functions, CASE) are still replaced by the columns they read.

## Consequences

**Positive:** the select-project-join parts of TPC-H run with the arithmetic they compute, interpreted and compiled,
and agree with DuckDB in value, type and scale; the next MR only adds the aggregation around them.
**Negative:** a join condition with arithmetic, e.g. `a.x = b.y + 1`, is a join predicate and gives no hash key, so a
simple plan refuses it as a cross product unless an equality of columns joins the two relations too.

## Out of scope & deferred

- Date arithmetic and INTERVAL (step 7b), `%` and integer division `//`, functions and CASE.
- DuckDB's names of unnamed computed outputs; quoted names with upper case letters (sqlglot lower-cases them).
- Integer overflow: DuckDB fails when `INTEGER * INTEGER` exceeds 32 bits; the integers here are exact.
- Equalities with arithmetic as hash keys (a join on computed values).

## Alternatives rejected

- Unnamed computed outputs named `_col_0`, … as sqlglot does: the names would differ from DuckDB's without notice.
- Computed outputs in the `Project`: it only selects columns; a computation is the job of `Map`.
- A join edge for `a.x = b.y + 1`: an edge pairs two columns, and the hash join of the simple plan keys on columns.

<!-- notes below: skill never overwrites past this marker -->

Note 2026-12-19 (review): the sentence "a string in `+ -`" under *Types as in DuckDB* is wrong for a string
literal. DuckDB casts a string literal to the type of the other operand: `o.total + '1'` gives the DOUBLE 3.5 for
2.50, `o.id * '2'` the INTEGER 2 for 1, also in WHERE. It rejects `o.id + '1'` and `'1' - o.id` for an INTEGER
column but computes them for a BIGINT column, and it rejects a literal that is no number such as `'x'` only when it
converts a row. As `INT` does not tell INTEGER from BIGINT, a string literal in arithmetic over a column is an
`UnsupportedSQLError` (not supported yet). A `ValueError` stays for a VARCHAR column in arithmetic and for a string
literal next to a date, which DuckDB rejects. The older folding of constants still makes every string in arithmetic
without a column a `ValueError`; DuckDB rejects `1 + '1'` and `-'2'` too, but computes `1.5 + '1'` as 2.5.

Note 2026-12-19 (review): an unnamed column in parentheses is named after the column at any depth, as in DuckDB
(`((o.id))` is `id`); sqlglot keeps the name only for one pair of parentheses.

### Division by zero differs from DuckDB (2026-12-19)

SQL `/` over columns becomes `Div`, which raises a `ValueError` on a zero divisor, as `arithmetic.div` does since
the arithmetic MR. DuckDB 1.1.3 (`ieee_floating_point_ops` on) gives a DOUBLE instead: `x / 0` is `inf`, `0 / 0` is
`NaN`, also for two integers; only `//` gives NULL. DuckDB also orders NaN above every number, so
`WHERE total / id > 1` keeps a row with `0 / 0`. Following DuckDB changes the shared arithmetic and the comparison
of floats, so it is a follow-up MR of its own (`division-by-zero-like-duckdb`); until then such a query fails
instead of returning `inf` or `NaN`.

Note 2026-12-19 (agy review): the first note's "a string literal next to a date, which DuckDB rejects" is wrong for
one case. DuckDB 1.1.3 casts the string literal of `'2024-01-02' - o.order_date` to a DATE and gives the BIGINT
number of days, also for a date literal on the right; for `INTERVAL 1 DAY - '1 day'` it casts the literal to an
INTERVAL. Both are date arithmetic and therefore an `UnsupportedSQLError`. DuckDB rejects every other place of a
string literal next to a date or an interval (`'2024-01-02' + o.order_date`, `o.order_date ± '2024-01-02'`,
`'1 day' - INTERVAL 1 DAY`) and a VARCHAR column next to a date, which stay a `ValueError`. A string left of
`- o.order_date` that is no date of the form yyyy-mm-dd (`'abc'`, `'2024-02-30'`) is a `ValueError`, as DuckDB fails
when it converts it for a row; DuckDB also accepts `'2024-1-5'`, which is refused here as for `DATE '2024-1-5'`. The
string of `INTERVAL … - '…'` is not checked.

Note 2026-12-19 (agy review): DuckDB 1.1.3 expands `(*)` and `(o.*)` in the SELECT list as `*` and `o.*`, so both
are translated alike; with a name they are refused as `* AS x` is. A `*` inside an expression, e.g. `(o.*) + 1` or
`WHERE * = 1`, is a Binder Error in DuckDB and a `ValueError` here.
