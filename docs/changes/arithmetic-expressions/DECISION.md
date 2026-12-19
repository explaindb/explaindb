# arithmetic-expressions — Arithmetic expressions with DuckDB's types
**Date:** 2026-12
**MR:** https://gitlab.cs.uni-saarland.de/bigdata/dbsys/explaindb/-/merge_requests/408
---
## Context

TPC-H computes over columns, e.g. the sum of `l_extendedprice * (1 - l_discount)` (Q3, Q5, Q10) or a product of three
factors (Q1). The expression trees of query processing know columns, constants and predicates, but no arithmetic. The
SQL translator (MR `sql-query-graph`) already computes arithmetic with DuckDB's types, for constants only: 38 decimal
digits that are never rounded, `/` and any float give a float, a division by zero or a result that is not finite is a
`ValueError`. Column arithmetic needs the same rules, at run time and in generated code. The `Map` operator that
computes new columns follows in its own MR (`map-operator`).

## Decision

- **One implementation of the rules.** A new module of query processing, `arithmetic`, holds `add`, `sub`, `mul`,
  `div` and `neg`, moved from the translator's folding; the translator calls them. The decimal context (38 digits,
  traps rounding) stays private to the module. Query processing does not import from the optimizer, so the code moves
  down a layer.
- **Rules for values from rows, beyond folding:** an operand must be exactly an `int`, a `Decimal` or a `float`
  (`bool`, `str`, dates and `None` are a `TypeError`); a NaN or infinite operand or result is a `ValueError`; a
  Decimal result has at most 38 digits and 38 after the point, a non-negative scale (a positive exponent is quantized
  to 0 in the 38-digit context) and is never a negative zero (`-1 * 0.00` is `0.00`). `neg` checks the same.
- **Types follow DuckDB:** `+ - *` of two ints give an int; with a Decimal a Decimal, whose scale Python's rules give
  as DuckDB's (`1.50 * 0.95 = 1.4250`); `/` and any float give a float.
- **Expressions** `Add`, `Sub`, `Mul`, `Div` and `Neg` share a base `_Arithmetic`, a `Value`: they nest, and
  comparisons accept them. Operands are values or numbers; a constant that is no number is a `TypeError` when built.
  Equality and hash are structural and include the class. `str()` is SQL: `Neg` always parenthesises its operand, a
  binary operand is parenthesised if it is arithmetic or starts with `-`, so no `--` (an SQL comment) can appear.
- **One code path for both modes:** `evaluate` calls the module's functions; `compile` emits a call of them, and
  `imports()` adds the import of the module. Generated code thus imports a module of the project: the plan has no
  types, so the typing happens at run time.
- **Differences to DuckDB, documented:** a division by zero and a non-finite float result are a `ValueError` (DuckDB:
  `inf`, `nan`); integers are exact (DuckDB's BIGINT overflows with an error); the scale of a Decimal result follows
  the scale of the values, not of the column type (data from DuckDB carry the column's scale).

## Consequences

**Positive:** arithmetic over columns in filters now, in computed columns with the Map operator next; folding,
interpreter and generated code share one set of rules, checked against DuckDB.
**Negative:** generated code depends on a project module; a few documented differences to DuckDB at the edges.

## Out of scope & deferred

- The `Map` operator (next MR): computed columns; it joins the imports of the generated code, and refuses a name the
  row has and a reference to a sibling's name, in both modes.
- SQL translation of arithmetic over columns, GROUP BY, aggregates, ORDER BY, LIMIT (7a-3); CASE (7a-4).
- `GroupBy` sums in Python's default decimal context and its `avg` of Decimals is a Decimal, not DuckDB's DOUBLE: 7a-3.
- Date arithmetic and `extract` on columns; vectorized arithmetic; NULL propagation.

## Alternatives rejected

- Rules written a second time: two copies drift (the first draft already did).
- Python's operators in `evaluate` and generated code: mixing Decimal and float raises, `/` of Decimals gives a Decimal.
- Python's default decimal context: rounds silently past 28 digits.
- Arithmetic and Map in one MR: larger review; the expressions are usable alone in filters.

<!-- notes below: skill never overwrites past this marker -->

### Comparisons of arithmetic (2026-12-19)

A comparison with an arithmetic operand (`Add`, `Sub`, `Mul`, `Div` or `Neg` on either side) compares through
`arithmetic.compare`, in `evaluate` and in the generated code: a `Decimal` or an `int` compared with a `float` is
converted to `float` first, as DuckDB casts a DECIMAL or an integer to DOUBLE (`1 / 10 = 0.1` is true, and so is
`2**53 + 1 = 2.0**53`). A comparison without an arithmetic operand keeps Python's operator and its generated code.
