# sql-null-predicates — NULL literal, IS [NOT] NULL and three-valued logic as in DuckDB
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/461
---
## Context

NULL already flows through query plans: from outer joins, a `CASE` without `ELSE`, aggregates over no row and scalar
subqueries without a row. But the predicates were two-valued: `evaluate` told only whether a predicate is true, a
comparison with `None` was false, and `NOT` was `not`. So `NOT (x = NULL)` was true here, while in SQL-92 and DuckDB
1.1.3 it is UNKNOWN and keeps no row. The translator therefore refused `NOT` over every value that may be NULL
(`_refuse_negated_null`, `_refuse_negated_subqueries`, `_refuse_negated_case_without_else`), and it refused the
`NULL` literal, `IS [NOT] NULL` and a `CASE` with a `NULL` result. Checked in DuckDB 1.1.3: `WHERE o.id = NULL` and
`WHERE NOT (o.id = NULL)` keep no row; `x NOT IN (1, NULL)` keeps no row; `typeof(o.id + NULL)` is INTEGER;
`CASE WHEN … THEN NULL ELSE o.total END` is a DECIMAL(15,2); `x IS UNKNOWN` and `x ISNULL` are `x IS NULL`;
`SELECT o.id IS NULL` is a BOOLEAN; `extract(year FROM NULL)` is a Binder Error.

## Decision

- **Kleene's logic as two tests.** Every `Predicate` has, besides `evaluate` (is it TRUE), the abstract
  `evaluate_false` (is it FALSE) and `compile_false`; UNKNOWN is neither. A comparison is FALSE exactly where the
  opposite comparison (`<` and `>=`, `=` and `<>`) is TRUE, by `arithmetic.compare`, whose order of values without
  NULL is total and which is false for `None`. `Like` is FALSE for a string that does not match. `And` is FALSE if a
  part is, `Or` if all are. `Not` swaps the two tests of its part and compiles in parentheses. `IsNull` and the
  Bloom filter check `InJoinFilter` are never UNKNOWN: their FALSE is `not` TRUE. Filters, `Case` conditions and join
  residuals read only `evaluate`, so nothing else changes; the compiled code keeps Python's short-circuit `and` and
  `or`; plan JSON is unchanged.
- **`IsNull` takes any value** (a column, a CASE, arithmetic, an aggregate), also in plan JSON; `str(Not(IsNull(x)))`
  is `x IS NOT NULL`.
- **The NULL literal** becomes `Null()` wherever a value may stand. Its kind `null` fits every kind in comparisons,
  arithmetic and `sum`/`avg`. Arithmetic over NULL is not folded (`o.total + NULL` stays `Add(o.total, NULL)`); in a
  `CASE`, a NULL result takes no part in the kind and the common type and is never converted. A derived-table column
  that shows only NULL is a number of the outer query (DuckDB stores the NULL type as an INTEGER).
- **`IS NULL`**, `ISNULL`, `IS UNKNOWN` become `IsNull`; `IS NOT NULL`, `NOTNULL` its `Not`.
- **The three refusals of NOT over NULL are removed.**
- **Nullability of derived-table columns** (which keeps a hash join from matching NULL with NULL) is a recursion over
  the value: NULL and a scalar subquery may be NULL; a column if its relation is nullable or it is such a column of a
  derived table; `count` never; `sum`, `avg`, `min` and `max` without GROUP BY or over a nullable argument; a `CASE`
  without ELSE or with a nullable result; arithmetic and `extract` over a nullable operand.
- **Refused** (`UnsupportedSQLError`; DuckDB accepts them): a condition as a value (`SELECT x IS NULL AS b`,
  `(x = 1) IS NULL`; DuckDB has a BOOLEAN), `IS TRUE`, `IS FALSE`, `NULL` as a whole condition (`WHERE NULL`, `… OR
  NULL`), `'a' + NULL`, date arithmetic with NULL, a WHERE conjunct over the nullable table of an outer join (as
  before), IN and NOT IN over a subquery column that may be NULL (as before, now also for NULL and CASE with a NULL
  result).
- **ValueError** (DuckDB rejects): `extract(year FROM NULL)`.

## Consequences

**Positive:** `NOT`, `NOT IN`, `NOT BETWEEN`, `NOT LIKE` and `NOT EXISTS` with a residual over values that may be NULL
give DuckDB's rows; `NULL`, `IS [NOT] NULL` work in outputs, CASE, WHERE, ON, HAVING and aggregates. Tests: Kleene
truth tables of NOT/AND/OR (over 100 formulas, expected values from DuckDB) in both modes; every comparison operator
with NULL, alone and under NOT; 90 shop queries against DuckDB, interpreted and compiled, each with and without the
semi-join reduction, among them a truth table of twelve formulas over a LEFT JOIN whose rows take all nine pairs of
TRUE, FALSE and UNKNOWN.
**Negative:** the text of a compiled `NOT` changed (`(arithmetic.compare('>=', …))` instead of `not (…)`); a
predicate class must now state its FALSE.

## Out of scope & deferred

- **B, `feat/sql-coalesce-nullif`:** `COALESCE`, `NULLIF`, `IS [NOT] DISTINCT FROM` (SQL:1999), each as a CASE, as
  SQL-92 defines them; a nullability rule that sees `COALESCE(x, 0)` as never NULL.
- **C, `feat/sql-post-join-filters`:** WHERE over the nullable table of an outer join, evaluated above the joins,
  e.g. the anti-join idiom `LEFT JOIN o … WHERE o.id IS NULL`.
- Nullable table columns (S10), BOOLEAN values, `NULLS FIRST`, `NULL` as a side of LIKE.

## Alternatives rejected

- `evaluate` returning `True`, `False` or `None`: changes the `Clause` contract that the stores use, and compiled
  `and`/`or`/`not` would need helper calls instead of Python's short-circuit operators.
- Pushing NOT down to the atoms in the translator (negation normal form): needs a NOT LIKE atom and rewrites
  `NOT (a < b)` into `a >= b` in the graph text; the two tests keep the tree as written.
- A default `evaluate_false = not evaluate`: a new predicate that forgot it would be wrong under NOT without any error.

<!-- notes below: skill never overwrites past this marker -->

### Plan review (Fable; agy over quota)

GO with conditions. Split into A (this step), B and C; `evaluate_false`/`compile_false` abstract. A compiled value
is always one Python unit (a call, a subscript, or in parentheses), so `IsNull` compiles to `… is None` safely.
Division by zero gives an infinity or NaN here and in DuckDB, not NULL.
