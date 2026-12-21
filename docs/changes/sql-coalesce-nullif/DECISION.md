# sql-coalesce-nullif — COALESCE, NULLIF and IS [NOT] DISTINCT FROM
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/463
---
## Context

Part A (`sql-null-predicates`) brought the NULL literal, `IS [NOT] NULL` and three-valued logic. The translator still
refused `COALESCE`, `IFNULL`, `NULLIF` and `IS [NOT] DISTINCT FROM` (SQL:1999), and it saw every `CASE` with a result
that may be NULL as nullable, so a derived-table column `COALESCE(t.x, 0)` could not be a join key. SQL-92 (6.9)
defines `COALESCE(v1, v2)` as `CASE WHEN v1 IS NOT NULL THEN v1 ELSE v2 END` and `NULLIF(a, b)` as
`CASE WHEN a = b THEN NULL ELSE a END`. Checked in DuckDB 1.1.3 on the shop data: `coalesce(o.id, o.total)` is a
DECIMAL(15,2), `coalesce(o.id, 1.5)` a DECIMAL(11,1), `coalesce(o.id, 1e0)` a DOUBLE (the common type of a CASE);
`nullif(o.id, 1.5)` an INTEGER that keeps 1, `nullif(o.total, 1e0)` a DECIMAL(15,2) (the type of the first argument,
compared in the common type); `coalesce(c.name, 1)` is a Binder Error, `nullif(c.name, 1)` a Conversion Error;
`ifnull` takes two arguments, and DuckDB has no `nvl`.

## Decision

- **COALESCE as a CASE.** `COALESCE(v1, …, vn)` (also `IFNULL(a, b)`) becomes
  `CASE WHEN v1 IS NOT NULL THEN v1 … ELSE vn END`, typed by the rule of CASE: NULL takes no part, the others get
  their common type. Each argument is translated once and shared by its test and its result. A COALESCE as an
  argument of a COALESCE is merged into it (same value and type), so nesting does not double the tree per level. One
  argument is the argument itself.
- **NULLIF as a CASE.** `NULLIF(a, b)` becomes `CASE WHEN a = b THEN NULL ELSE a END`: the type of `a`, the kind check
  of `=`.
- **IS [NOT] DISTINCT FROM.** `a IS NOT DISTINCT FROM b` becomes
  `(a IS NULL AND b IS NULL) OR (a IS NOT NULL AND b IS NOT NULL AND a = b)`, which is never UNKNOWN; a constant side
  drops its tests (`x IS NOT NULL AND x = 5`), a NULL side leaves `IS NULL` of the other. `IS DISTINCT FROM` is its
  NOT. Between two tables it is a join predicate, no hash-join edge.
- **No folding.** COALESCE and NULLIF over constants stay a CASE, as a CASE does.
- **Nullability.** A CASE branch whose condition is `r IS NOT NULL` and whose result is `r` (or `r` converted to the
  common type) gives no NULL, so `COALESCE(t.x, 0)` is never NULL and may be a hash-join key, also of `NOT IN`;
  `COALESCE(x, NULL)`, `COALESCE` of values that may all be NULL, `NULLIF` and a test that guards another value stay
  nullable.
- **`IS NULL` of a constant** compiles to `False` (its NOT to `True`): a constant is never NULL, and Python warns about
  `1 is None`.
- **Refused** (`UnsupportedSQLError`, DuckDB accepts): a string literal next to another kind (`coalesce(o.id, 'a')`,
  DuckDB casts it, as in CASE), an unnamed COALESCE or NULLIF output (DuckDB names it `COALESCE(o.id, 0)`), COALESCE as
  a group key or as an ORDER BY value that is no output, date arithmetic with them, and IS DISTINCT FROM as a value (a
  BOOLEAN). IS NOT DISTINCT FROM as the only link of two tables is a join predicate, no edge, so the simple plan fails
  with the cross-product ValueError, as for `o.id < c.id`.
- **ValueError** (DuckDB rejects): kinds that DuckDB does not mix or compare, `nvl` and `"coalesce"` (in double
  quotes), `ifnull` with other than two arguments, a comma before the closing parenthesis of `ifnull` and `nullif`
  (DuckDB allows it for `coalesce`), and `??`. sqlglot reads them as COALESCE or NULLIF, so the tokens are checked.

## Consequences

**Positive:** the usual NULL idioms translate, e.g. `coalesce(sum(o.total), 0)` over no row, `coalesce(o.total, 0)`
over a LEFT JOIN, `nullif(x, 0)` against a division by zero. Tests: 48 shop queries against DuckDB with DuckDB's types
and scales, interpreted and compiled, each with and without the semi-join reduction (in SELECT, WHERE, ON, HAVING,
ORDER BY, aggregate arguments, CASE, group and join keys through derived tables, over outer joins, aggregates over no
row, scalar subqueries without a row, NULL literals), a COALESCE nested 30 deep, and translator tests of the trees,
the nullability and every refusal.
**Negative:** the graph shows the CASE, not the COALESCE as written. A NULLIF nested in the first argument of a NULLIF
doubles that argument per level (it is the condition and the ELSE), which is fine for the depths written by hand.

## Out of scope & deferred

- `IS NOT DISTINCT FROM` as a hash-join key; DuckDB's names of unnamed COALESCE/NULLIF outputs; expressions as group
  keys; string literals cast to the other kind in comparisons (`nullif(o.id, '1')` and `o.id IS DISTINCT FROM '3'` are
  a ValueError here as `o.id = '1'` is, although DuckDB accepts them).
- Part C, `feat/sql-post-join-filters`: WHERE over the nullable table of an outer join.

## Alternatives rejected

- Rewriting COALESCE and NULLIF into a CASE in the sqlglot tree: the messages would show a CASE nobody wrote, and a
  nested COALESCE would translate each argument twice per level.
- New expression classes `Coalesce`, `NullIf`, `IsNotDistinctFrom`: SQL-92 defines them by CASE, which already has
  typing, evaluation, compiled code and plan JSON.
- `(a IS NULL AND b IS NULL) OR a = b` for IS NOT DISTINCT FROM: UNKNOWN when one side is NULL, so its NOT would be
  wrong.

<!-- notes below: skill never overwrites past this marker -->

### Plan review (Fable; agy over quota)

GO with conditions, all taken over: merge nested COALESCE (the tree would double per level), check `ifnull` arity and
`nvl` against DuckDB, the `_may_be_null` guard only for the exact `r IS NOT NULL` / `r` pair with negative tests,
messages name COALESCE and NULLIF, `min(NULL)` takes the full form of IS NOT DISTINCT FROM, more tests (HAVING, CASE,
NULLIF over aggregates and subqueries, strings and dates).
